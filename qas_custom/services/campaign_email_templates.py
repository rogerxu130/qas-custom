"""Name formatting and the isolated Campaign email template renderer."""

import re
import secrets
from html import escape, unescape

import bleach
import frappe
import markdown2
from frappe import _
from jinja2 import StrictUndefined, TemplateError, Undefined, meta, nodes
from jinja2.sandbox import ImmutableSandboxedEnvironment

VARIABLES = {"parent_first_name", "child_names", "child_count", "campus", "review_link", "classes"}
TAGS = {"p", "br", "strong", "em", "ol", "ul", "li", "a", "h1", "h2", "h3", "blockquote", "hr"}
URL = re.compile(r'https?://[^\s<>"，。；（）]*[^\s<>"，。；（）.,;:!?)]')
LETTERS = "A-Za-z\u00c0-\u00d6\u00d8-\u00f6\u00f8-\u024f"
NAME_WORD = re.compile(f"[{LETTERS}]+(?:['’\u002d][{LETTERS}]+)*")


def first_word(name):
    match = NAME_WORD.search(name or "")
    if not match:
        return (name or "").strip()
    word = match[0]
    if word.isupper() and len(word) > 3:
        word = word.lower()
    return word[0].upper() + word[1:]


def preferred_name(original, preferred):
    return (preferred or "").strip() or first_word(original)


def join_children(names, language):
    if len(names) < 2:
        return "".join(names)
    if language == "Chinese":
        return "、".join(names[:-1]) + " 和 " + names[-1]
    return ", ".join(names[:-1]) + " and " + names[-1]


def _default(value, fallback="", _boolean=True):
    return fallback if isinstance(value, Undefined) or value in (None, "") else value


def _add_links(markup):
    parts = re.split(r"(<a\b[^>]*>.*?</a>|<[^>]+>)", markup, flags=re.S)
    return "".join(
        part if part.startswith("<") else URL.sub(
            lambda match: f'<a href="{escape(unescape(match[0]), quote=True)}">{match[0]}</a>', part,
        )
        for part in parts
    )


def _render(source, context, *, subject=False):
    values = []
    blanks = set()
    prefix = "Q" + secrets.token_hex(6) + "X"

    def output(value, label):
        text = "" if value is None else " ".join(str(value).split())
        if not text:
            blanks.add(label)
        values.append(text)
        return f"{prefix}{len(values) - 1}E"

    env = ImmutableSandboxedEnvironment(undefined=StrictUndefined, trim_blocks=True, lstrip_blocks=True)
    env.globals.clear()
    env.filters = {name: env.filters[name] for name in ("title", "upper", "lower", "trim", "replace")}
    env.filters.update(first_word=first_word, default=_default, d=_default, campaign_output=output)
    try:
        tree = env.parse(source or "")
        # Campaign templates can output scalar values and branch on them. No
        # callable objects, attributes, loops, imports, or arithmetic are needed.
        allowed = (
            nodes.Output, nodes.TemplateData, nodes.Name, nodes.Const, nodes.If, nodes.Compare,
            nodes.Operand, nodes.And, nodes.Or, nodes.Not, nodes.Filter, nodes.Keyword,
        )
        for node in tree.find_all(nodes.Node):
            if not isinstance(node, allowed) or isinstance(node, nodes.Filter) and node.name == "campaign_output":
                frappe.throw(_("Unsupported template expression on line {0}.").format(node.lineno))
        unknown = sorted(meta.find_undeclared_variables(tree) - VARIABLES)
        if unknown:
            frappe.throw(_("Unknown template variables: {0}.").format(", ".join(unknown)))
        for node in tree.find_all(nodes.Output):
            for index, expression in enumerate(node.nodes):
                if isinstance(expression, nodes.TemplateData):
                    continue
                variables = [expression] if isinstance(expression, nodes.Name) else expression.find_all(nodes.Name)
                label = ", ".join(sorted({variable.name for variable in variables})) or _("expression")
                node.nodes[index] = nodes.Filter(
                    expression, "campaign_output", [nodes.Const(label)], [], None, None,
                ).set_lineno(expression.lineno)
        text = env.from_string(tree).render(context)
    except (TemplateError, TypeError, ValueError, AttributeError) as error:
        # Runtime exceptions can embed a recipient's values. Keep them out of messages.
        line = getattr(error, "lineno", None)
        if not line:
            frappe.throw(_("The template could not render with these values. Check its expressions and filters."))
        frappe.throw(_("Invalid template syntax or filter on line {0}.").format(line))

    def fill(content, convert):
        return re.sub(prefix + r"(\d+)E", lambda match: convert(values[int(match[1])]), content)

    plain = fill(text, str)
    if subject:
        return " ".join(plain.split()), blanks
    markup = markdown2.markdown(text, extras={"cuddled-lists": None, "breaks": {"on_newline": True}})
    cleaned = bleach.clean(
        fill(markup, escape), tags=TAGS, attributes={"a": ["href"]},
        protocols={"http", "https", "mailto"}, strip=True,
    )
    return _add_links(cleaned), plain, blanks


def render_template(subject, body, context):
    subject, subject_blanks = _render(subject, context, subject=True)
    markup, plain, body_blanks = _render(body, context)
    return subject, markup, plain, sorted(subject_blanks | body_blanks)


def validate_template(subject, body):
    sample = dict(parent_first_name="Abby", campus="Sample Campus",
                  review_link="https://example.test/review", classes="Drawing")
    for children in (["Mia"], ["Mia", "Leo"]):
        rendered_subject, _html, _text, blanks = render_template(
            subject, body, {**sample, "child_names": join_children(children, "English"), "child_count": len(children)},
        )
        if blanks:
            frappe.throw(_("Template has empty values: {0}.").format(", ".join(blanks)))
        if not rendered_subject:
            frappe.throw(_("Enter a subject that renders as text."))
