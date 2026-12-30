from html import escape
from urllib.parse import urlencode

import frappe
from frappe.rate_limiter import rate_limit
from frappe.utils import cint
from werkzeug.wrappers import Response

from qas_custom.services import trial_checkout

ENTRY = "/api/method/qas_custom.api.trial_checkout.start"
RETRY_SECONDS = 2
MAX_RETRIES = 10
RESUME_COOKIE = "qas_trial_resume"


@frappe.whitelist(allow_guest=True, methods=["GET"])
@rate_limit(limit=60, seconds=60)
def start(form=None, sid=None, pay_key=None, t=None, n=None, resume=None, **ignored):
	"""Take a parent from the website form, or a payment link, to Stripe."""
	request = frappe.request
	client_ip, user_agent = frappe.local.request_ip, request.headers.get("User-Agent")
	if cint(resume):
		# The "payment incomplete" page of the website links here without any key.
		query = {"resume": 1}
		inquiry, may_arrive_soon = trial_checkout.read_link_token(request.cookies.get(RESUME_COOKIE)), False
	else:
		query = {"t": t} if t else {"form": form or "", "sid": sid or "", "pay_key": pay_key or ""}
		inquiry, may_arrive_soon = trial_checkout.find_entry(form, sid, pay_key, t)
	if inquiry:
		url = trial_checkout.begin_payment(inquiry, client_ip, user_agent)
		if url:
			response = _respond("", 303, Location=url)
			response.set_cookie(
				RESUME_COOKIE, trial_checkout.resume_token(inquiry), max_age=trial_checkout.RESUME_HOURS * 3600,
				path=ENTRY, secure=True, httponly=True, samesite="Lax",
			)
			return response
	elif may_arrive_soon and cint(n) < MAX_RETRIES:
		# The form delivery normally arrives within seconds; never hold a worker waiting for it.
		target = ENTRY + "?" + urlencode({**query, "n": cint(n) + 1})
		return _respond(_page(
			"Preparing your payment…", "<p>This usually takes a few seconds. Please keep this page open.</p>",
			head=f'<meta http-equiv="refresh" content="{RETRY_SECONDS};url={escape(target)}">',
		))
	return _respond(_page(
		"We’ve received your booking request.",
		f'<p>We’ll be in touch shortly.</p><p>Questions? Call <a href="tel:0422688077">{trial_checkout.SCHOOL_PHONE}</a>.</p>'
		f'<p><a class="button" href="{escape(ENTRY + "?" + urlencode(query))}">Try again</a></p>',
	))


def _respond(body, status=200, **headers):
	response = Response(body, status=status, content_type="text/html; charset=utf-8")
	# The address holds a payment key: keep it out of caches, referrers and search.
	# The live web server replaces Referrer-Policy with a looser one, so _page() repeats it in the HTML.
	response.headers.update({
		"Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Robots-Tag": "noindex", **headers,
	})
	return response


def _page(title, content, head=""):
	return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex">
<meta name="referrer" content="no-referrer">{head}
<title>Queensland Art School</title><style>
body{{margin:0;min-height:100vh;display:grid;place-items:center;background:#f8fafc;color:#172033;font:17px/1.5 Arial,sans-serif}}
main{{max-width:460px;margin:24px;padding:32px;background:#fff;border:1px solid #e5e7eb;border-radius:14px;text-align:center}}
h1{{margin:0 0 12px;font-size:24px;line-height:1.3}}a{{color:#172033}}
.button{{display:inline-block;margin-top:8px;padding:12px 24px;border-radius:8px;background:#172033;color:#fff;text-decoration:none;font-weight:700}}
</style></head><body><main><h1>{title}</h1>{content}</main></body></html>"""
