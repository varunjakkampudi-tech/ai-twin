"""Record one short avatar session for lip-sync/face self-review.

Varun instruction 2026-12-27: Muse records and watches itself; Varun does
final testing. Joins a real LiveKit room on the Oracle VM, asks 5 cached
questions, saves avatar video frames (JPEG ~10fps) + avatar audio (PCM)
with a timing manifest, for local assembly into mp4 and frame inspection.
Secrets from agent/.env, never printed. Keep session short (Simli minutes).
"""
from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from live_harness import (AGENT_DIR, LATENCY_QUESTIONS, SR, Listener,
                          ask, deepgram_transcribe, load_env,
                          wait_response)

QUESTIONS = LATENCY_QUESTIONS[:5]


class Recorder(Listener):
    def __init__(self, out_dir: Path):
        super().__init__()
        self.out = out_dir
        self.frames = []  # (t_rel, filename)
        self.t0 = None
        self.frame_count = 0
        self.dims = None

    async def video_task(self, track):
        from livekit import rtc
        from PIL import Image
        stream = rtc.VideoStream(track)
        last_saved = 0.0
        async for ev in stream:
            self.video_frames += 1
            now = time.monotonic()
            if self.t0 is None:
                self.t0 = now
            if now - last_saved < 0.1:  # ~10 fps
                continue
            last_saved = now
            frame = ev.frame.convert(rtc.VideoBufferType.RGB24)
            self.dims = (frame.width, frame.height)
            img = Image.frombytes("RGB", self.dims, bytes(frame.data))
            name = f"f{self.frame_count:05d}.jpg"
            img.save(self.out / name, quality=88)
            self.frames.append((round(now - self.t0, 3), name))
            self.frame_count += 1


async def main_async() -> dict:
    from livekit import api, rtc
    env = load_env()
    stamp = time.strftime("%Y%m%dT%H%M%S")
    out = AGENT_DIR / "sessions" / f"recording-{stamp}"
    out.mkdir(parents=True, exist_ok=True)
    room_name = f"record-{int(time.time())}"
    lk_url = env["LIVEKIT_URL"]
    lk = api.LiveKitAPI(lk_url.replace("wss://", "https://"),
                        env["LIVEKIT_API_KEY"], env["LIVEKIT_API_SECRET"])
    await lk.room.create_room(api.CreateRoomRequest(name=room_name))
    await lk.agent_dispatch.create_dispatch(
        api.CreateAgentDispatchRequest(
            agent_name=env.get("LIVEKIT_AGENT_NAME", "viswatra-ai-twin"),
            room=room_name))
    token = (api.AccessToken(env["LIVEKIT_API_KEY"],
                             env["LIVEKIT_API_SECRET"])
             .with_identity("record-participant")
             .with_name("Test Participant")
             .with_metadata(json.dumps(
                 {"consent_subject": env.get("CONSENT_SUBJECT",
                                             "smoke-test")}))
             .with_grants(api.VideoGrants(
                 room_join=True, room=room_name, can_publish=True,
                 can_subscribe=True))
             .to_jwt())
    room = rtc.Room()
    rec = Recorder(out)
    tasks = []

    @room.on("track_subscribed")
    def _on_track(track, pub, participant):
        rec.participants.add(participant.identity)
        if track.kind == rtc.TrackKind.KIND_AUDIO:
            tasks.append(asyncio.create_task(
                rec.audio_task(track, participant.identity)))
        elif track.kind == rtc.TrackKind.KIND_VIDEO:
            tasks.append(asyncio.create_task(rec.video_task(track)))

    @room.on("participant_connected")
    def _on_part(p):
        rec.participants.add(p.identity)

    await room.connect(lk_url, token)
    source = rtc.AudioSource(SR, 1)
    track = rtc.LocalAudioTrack.create_audio_track("mic", source)
    await room.local_participant.publish_track(
        track, rtc.TrackPublishOptions(
            source=rtc.TrackSource.SOURCE_MICROPHONE))
    session_start = time.monotonic()
    turns = []
    try:
        for _ in range(1200):
            if any("simli" in i or "avatar" in i
                   for i in rec.participants):
                break
            await asyncio.sleep(0.1)
        lat, pcm_g, _, _ = await wait_response(
            rec, time.monotonic() - 5, timeout=60)
        greeting = await deepgram_transcribe(env, pcm_g)
        print("GREETING:", greeting[:200], flush=True)
        for i, q in enumerate(QUESTIONS):
            r = await ask(env, source, rec, q)
            turns.append(r)
            print(f"TURN {i+1} latency={r['latency_ms']}ms "
                  f"resp={r['response'][:100]!r}", flush=True)
        await asyncio.sleep(2)
    finally:
        await room.disconnect()
        for t in tasks:
            t.cancel()
        await lk.aclose()
    # avatar audio buffer (prefer simli identity)
    audio_rel_start = None
    for identity, (buf, start) in rec.buffers.items():
        if "simli" in identity or "avatar" in identity:
            (out / "avatar.pcm").write_bytes(bytes(buf))
            audio_rel_start = round(start - rec.t0, 3) if rec.t0 else None
            break
    manifest = {
        "room": room_name, "stamp": stamp,
        "session_seconds": round(time.monotonic() - session_start, 1),
        "participants": sorted(rec.participants),
        "video_frames_received": rec.video_frames,
        "frames_saved": rec.frame_count, "dims": rec.dims,
        "audio_rel_start_s": audio_rel_start, "sample_rate": SR,
        "frames": rec.frames, "greeting": greeting[:400],
        "turns": turns,
        "tts_provider": env.get("TTS_PROVIDER", "cartesia"),
    }
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2))
    print("RECORDING", out)
    print(json.dumps({k: manifest[k] for k in
                      ["session_seconds", "video_frames_received",
                       "frames_saved", "dims", "audio_rel_start_s",
                       "tts_provider"]}, indent=2))
    return manifest


if __name__ == "__main__":
    asyncio.run(main_async())
