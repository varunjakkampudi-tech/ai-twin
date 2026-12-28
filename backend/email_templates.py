"""Premium transactional email templates (Resend/OpenRouter standard).

Every template: specific subject, <90-char preheader, single column,
44px+ button, 16px body, large monospace OTP, plain-text part always,
dark-mode + mobile styles, images-off safe (no image dependency),
escaped variables, no marketing content, no secrets beyond the
intended code/link, receipt idempotency key guidance in docs.
Brand: navy #071a3d + gold accent, matching the studio.
"""
from __future__ import annotations
import html

BRAND = "AI Twin"
NAVY, GOLD, INK, MUTED, BG, CARD = "#071a3d", "#c9a227", "#14213d", "#5b6b82", "#eef1f6", "#ffffff"

def _e(v) -> str: return html.escape(str(v if v is not None else ""), quote=True)

def _layout(preheader, heading, body_html, cta_label="", cta_url="", footer_note=""):
    cta = ""
    if cta_label and cta_url:
        cta = (f'<tr><td style="padding:8px 0 4px"><a href="{_e(cta_url)}" '
               f'style="display:inline-block;min-height:44px;line-height:44px;padding:0 28px;'
               f'background:{NAVY};color:#ffffff;text-decoration:none;border-radius:10px;'
               f'font-weight:700;font-size:16px">{_e(cta_label)}</a></td></tr>')
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="light dark"><title>{_e(heading)}</title>
<style>@media only screen and (max-width:560px){{.card{{width:100%!important;border-radius:0!important}}.pad{{padding:24px 20px!important}}}}
@media (prefers-color-scheme:dark){{body{{background:#0b1220!important}}.card{{background:#131c2e!important}}.ink{{color:#e8edf5!important}}.muted{{color:#a7b3c4!important}}}}</style></head>
<body style="margin:0;background:{BG};font-family:-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif">
<div style="display:none;max-height:0;overflow:hidden">{_e(preheader)}</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr><td align="center" style="padding:32px 12px">
<table role="presentation" class="card" width="560" cellpadding="0" cellspacing="0" style="background:{CARD};border-radius:16px;overflow:hidden">
<tr><td style="background:{NAVY};padding:22px 32px"><span style="color:#fff;font-size:20px;font-weight:800">AI Twin</span>
<span style="color:{GOLD};font-size:13px;font-weight:700">&nbsp;· Disclosed AI representative</span></td></tr>
<tr><td class="pad" style="padding:32px">
<h1 class="ink" style="margin:0 0 14px;font-size:24px;line-height:1.25;color:{INK}">{_e(heading)}</h1>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0">{body_html}{cta}</table>
<p class="muted" style="margin:22px 0 0;font-size:13px;line-height:1.6;color:{MUTED}">{_e(footer_note)}</p>
</td></tr>
<tr><td style="padding:18px 32px;border-top:1px solid #e3e8f0">
<p class="muted" style="margin:0;font-size:12px;line-height:1.6;color:{MUTED}">AI Twin by Viswatra Technologies · Hitech City, Hyderabad<br>
This is a transactional email about your account. Replies reach a monitored inbox.</p></td></tr>
</table></td></tr></table></body></html>"""

def _p(text): return f'<tr><td class="ink" style="padding:0 0 14px;font-size:16px;line-height:1.65;color:{INK}">{text}</td></tr>'
def _rows(pairs):
    cells = "".join(f'<tr><td class="muted" style="padding:8px 0;font-size:14px;color:{MUTED}">{_e(k)}</td>'
                    f'<td class="ink" align="right" style="padding:8px 0;font-size:14px;font-weight:700;color:{INK}">{_e(v)}</td></tr>' for k, v in pairs)
    return f'<tr><td style="padding:6px 0 14px"><table role="presentation" width="100%" cellpadding="0" cellspacing="0">{cells}</table></td></tr>'

def render(kind: str, **v) -> dict:
    """Return {subject, preheader, html, text}. Raises on unknown kind."""
    name = v.get("name") or "there"
    if kind == "otp":
        code, mins = v["code"], v.get("expires_minutes", 10)
        body = _p(f"Hi {_e(name)}, use this one-time code to sign in to AI Twin:") + \
            f'<tr><td align="center" style="padding:10px 0 16px"><span style="display:inline-block;background:{BG};border:1px solid #d8e0ec;border-radius:12px;padding:16px 28px;font-family:ui-monospace,Menlo,Consolas,monospace;font-size:32px;letter-spacing:6px;font-weight:800;color:{NAVY}">{_e(code)}</span></td></tr>' + \
            _p(f"It expires in <strong>{_e(mins)} minutes</strong>. Never share this code — AI Twin will never ask for it.")
        return _out("Your AI Twin sign-in code", f"Your code expires in {mins} minutes", "Your sign-in code", body,
                    f"Your AI Twin sign-in code is {code}. It expires in {mins} minutes. Never share it. If you did not request it, ignore this email.",
                    "Didn't request this? Ignore this email — your account stays secure.")
    if kind == "welcome":
        body = _p(f"Welcome, {_e(name)}. Your AI Twin workspace is ready.") + _p("Next step: add your approved knowledge, set consent, and prepare your first disclosed meeting. A human can take over at any time.")
        return _out("Welcome to AI Twin — your workspace is ready", "Add approved knowledge and prepare your first meeting", "Welcome to AI Twin", body,
                    f"Welcome, {name}. Your AI Twin workspace is ready. Next: add approved knowledge, set consent, prepare your first disclosed meeting.",
                    "", "Open your workspace", v.get("action_url", ""))
    if kind == "account_created":
        body = _p(f"Hi {_e(name)}, your AI Twin account was created for <strong>{_e(v.get('account_email',''))}</strong>.") + _rows([("Workspace", v.get("workspace", "My workspace")), ("Plan", v.get("plan", "Trial"))])
        return _out("Your AI Twin account is ready", "Account created — workspace and plan details inside", "Account created", body,
                    f"Your AI Twin account was created for {v.get('account_email','')}. Workspace: {v.get('workspace','My workspace')}. Plan: {v.get('plan','Trial')}.",
                    "If this wasn't you, contact support immediately.", "Open AI Twin", v.get("action_url", ""))
    if kind == "invite":
        body = _p(f"<strong>{_e(v.get('inviter','A teammate'))}</strong> invited you to join <strong>{_e(v.get('workspace','a workspace'))}</strong> on AI Twin as {_e(v.get('role','member'))}.") + _p("This invite expires soon and can be used once.")
        return _out(f"You're invited to {v.get('workspace','a workspace')} on AI Twin", "Accept your workspace invite", "Workspace invite", body,
                    f"{v.get('inviter','A teammate')} invited you to {v.get('workspace','a workspace')} on AI Twin as {v.get('role','member')}. Accept: {v.get('action_url','')}",
                    "If you weren't expecting this invite, ignore this email.", "Accept invite", v.get("action_url", ""))
    if kind == "reset":
        body = _p(f"Hi {_e(name)}, use the button below to reset your access. The link is single-use and expires in {_e(v.get('expires_minutes',30))} minutes.")
        return _out("Reset your AI Twin access", "Single-use reset link inside", "Reset your access", body,
                    f"Reset your AI Twin access: {v.get('action_url','')} (single-use, expires in {v.get('expires_minutes',30)} minutes). If you didn't request it, ignore this email.",
                    "AI Twin will never ask for your code or password.", "Reset access", v.get("action_url", ""))
    if kind in ("receipt", "payment_success"):
        amount = v.get("amount", "")
        body = _p(f"Hi {_e(name)}, your payment was successful. Keep this receipt for your records.") + _rows([
            ("Receipt", v.get("receipt_id", "")), ("Plan", v.get("plan", "")), ("Amount paid", amount),
            ("Date", v.get("date", "")), ("Payment method", v.get("method", "")), ("Next renewal", v.get("renewal", "—"))])
        return _out(f"Your AI Twin receipt — {amount}", f"Payment confirmed · {v.get('plan','')}", "Payment received", body,
                    f"AI Twin receipt {v.get('receipt_id','')}: {amount} for {v.get('plan','')} on {v.get('date','')} via {v.get('method','')}. Next renewal: {v.get('renewal','—')}.",
                    "Tax invoice is available in billing settings.", "View billing", v.get("action_url", ""))
    if kind == "invoice":
        body = _p(f"Hi {_e(name)}, invoice <strong>{_e(v.get('invoice_id',''))}</strong> is ready.") + _rows([
            ("Amount due", v.get("amount", "")), ("Due date", v.get("due_date", "")), ("Plan", v.get("plan", ""))])
        return _out(f"AI Twin invoice {v.get('invoice_id','')} — {v.get('amount','')} due {v.get('due_date','')}", "Invoice ready to pay", "Invoice ready", body,
                    f"AI Twin invoice {v.get('invoice_id','')}: {v.get('amount','')} due {v.get('due_date','')}. Pay: {v.get('action_url','')}",
                    "", "Pay invoice", v.get("action_url", ""))
    if kind == "payment_failed":
        body = _p(f"Hi {_e(name)}, we couldn't process your payment for <strong>{_e(v.get('plan',''))}</strong> ({_e(v.get('amount',''))}).") + _p("Update your payment method to keep your workspace active. No further charge was made.")
        return _out("Action needed: AI Twin payment failed", "Update your payment method to stay active", "Payment failed", body,
                    f"We couldn't process your AI Twin payment for {v.get('plan','')} ({v.get('amount','')}). Update payment method: {v.get('action_url','')}",
                    "", "Update payment method", v.get("action_url", ""))
    if kind == "billing_reminder":
        body = _p(f"Hi {_e(name)}, your <strong>{_e(v.get('plan',''))}</strong> plan renews on {_e(v.get('renewal',''))} for {_e(v.get('amount',''))}.")
        return _out(f"AI Twin renews on {v.get('renewal','')}", "Renewal reminder — manage billing anytime", "Upcoming renewal", body,
                    f"Your AI Twin {v.get('plan','')} plan renews on {v.get('renewal','')} for {v.get('amount','')}. Manage: {v.get('action_url','')}",
                    "", "Manage billing", v.get("action_url", ""))
    if kind == "usage_threshold":
        body = _p(f"Hi {_e(name)}, you've used <strong>{_e(v.get('percent',''))}%</strong> of your included meeting minutes ({_e(v.get('used',''))} of {_e(v.get('included',''))}).") + _p("Meetings stop at the cap — no surprise overage charge.")
        return _out("AI Twin usage alert — minutes running low", "No surprise overage; meetings stop at the cap", "Usage alert", body,
                    f"You've used {v.get('percent','')}% of included minutes ({v.get('used','')} of {v.get('included','')}). Meetings stop at the cap.",
                    "", "View usage", v.get("action_url", ""))
    raise ValueError(f"unknown email template: {kind}")

def _out(subject, preheader, heading, body, text, footer, cta_label="", cta_url=""):
    return {"subject": subject, "preheader": preheader[:90],
            "html": _layout(preheader, heading, body, cta_label, cta_url, footer),
            "text": text + "\n\n— AI Twin by Viswatra Technologies"}

TEMPLATE_KINDS = ("otp", "welcome", "account_created", "invite", "reset",
                  "receipt", "payment_success", "invoice", "payment_failed",
                  "billing_reminder", "usage_threshold")
