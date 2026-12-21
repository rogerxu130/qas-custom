from urllib.parse import urlsplit

import frappe
from frappe import _
from frappe.model.document import Document


class Campus(Document):
    def validate(self):
        url = (self.google_review_url or "").strip()
        if url and not valid_review_url(url):
            frappe.throw(_("Google review link must be a valid https:// URL."))
        self.google_review_url = url or None


def valid_review_url(url):
    try:
        return url.startswith("https://") and not any(char.isspace() for char in url) and bool(urlsplit(url).hostname)
    except ValueError:
        return False
