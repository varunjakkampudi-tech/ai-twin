"""Shared SaaS constants/helpers (split from saas.py monolith)."""
import ipaddress, json, re, urllib.parse, urllib.request

PLANS = {
    "trial": {"price_inr": 0, "minutes": 10, "seats": 1},
    "starter": {"price_inr": 3499, "minutes": 250, "seats": 3},
    "pro": {"price_inr": 9999, "minutes": 750, "seats": 10},
    "team": {"price_inr": 24999, "minutes": 2000, "seats": 25},
}
GST_RATE = 0.18  # plan prices are ex-GST (docs/BUDGET-PRICING.md)
def gst_breakdown(plan):
    ex = PLANS[plan]["price_inr"]; gst = round(ex * GST_RATE, 2)
    return {"amount_ex_gst_inr": ex, "gst_inr": gst, "amount_inr": round(ex + gst, 2), "amount_paise": int(round((ex + gst) * 100))}
ROLES = {"member": 1, "operator": 2, "admin": 3, "owner": 4}
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

def _safe_https_url(value):
    """Checkout redirect URLs: https only, real host, no credentials."""
    if not isinstance(value, str) or not value.strip() or len(value)>500:
        return ""
    try:
        u=urllib.parse.urlsplit(value.strip())
    except ValueError:
        return ""
    if u.scheme!="https" or not u.hostname or u.username or u.password:
        return ""
    if u.fragment or _is_private_host(u.hostname):
        return ""
    return value.strip()

OUTBOUND_HOSTS = {"api.resend.com", "api.razorpay.com", "api.stripe.com"}
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # never follow redirects to unvalidated hosts (SSRF)
def _is_private_host(host):
    host=(host or "").lower().rstrip(".")
    if host in ("localhost",) or host.endswith((".local",".internal",".invalid")):
        return True
    try:
        ip=ipaddress.ip_address(host)
    except ValueError:
        return False
    return not ip.is_global
def _assert_outbound_url(url):
    u=urllib.parse.urlsplit(str(url or ""))
    if u.scheme!="https" or u.hostname not in OUTBOUND_HOSTS or u.username or u.password or _is_private_host(u.hostname):
        raise ValueError("outbound URL not allowlisted")
    return url
def _urlopen_no_redirect(request, timeout):
    _assert_outbound_url(request.full_url)
    return urllib.request.build_opener(_NoRedirect).open(request, timeout=timeout)
def _nested_secret(obj, depth=0):
    if depth>8: return True
    if isinstance(obj, dict):
        for k,v in obj.items():
            if re.search(r"(?i)(secret|password|passwd|api[_-]?key|access[_-]?token|refresh[_-]?token|private[_-]?key|credential|^token$)", str(k)):
                return True
            if _nested_secret(v, depth+1): return True
    elif isinstance(obj,(list,tuple)):
        return any(_nested_secret(v,depth+1) for v in obj)
    elif isinstance(obj,str):
        return bool(re.search(r"(?i)(bearer\s+\S+|re_[A-Za-z0-9_\-]{8,}|sk-[A-Za-z0-9_\-]{8,}|(?:secret|password|api[_-]?key|token)\s*[:=]\s*\S+)", obj))
    return False

def _bounded_int(value, default, lo, hi):
    if isinstance(value,bool):
        return default
    try:
        return max(lo,min(int(value),hi))
    except (TypeError,ValueError):
        return default

