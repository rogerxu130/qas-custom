"""Campaign delivery tests using fictional families on a dedicated site."""

from unittest import TestCase

import frappe

from qas_custom.services.campaign_email_templates import first_word, join_children, preferred_name, render_template


class TestCampaignEmailTemplates(TestCase):
    def test_default_names(self):
        names = {
            "Abby abby": "Abby", "andre": "Andre", "Ava(Hanling) wang": "Ava",
            "果果 Celine silin": "Celine", "Ethan wan": "Ethan", "Mary-Jane Lee": "Mary-Jane",
            "O'Brien": "O'Brien", "JJ lee": "JJ", "张伟": "张伟", "ETHAN wan": "Ethan",
        }
        for original, expected in names.items():
            with self.subTest(original=original):
                self.assertEqual(expected, first_word(original))
        self.assertEqual("Abigail", preferred_name("Abby abby", "Abigail"))
        self.assertEqual("Abby", preferred_name("Abby abby", ""))
        self.assertEqual("Mia and Leo", join_children(["Mia", "Leo"], "English"))
        self.assertEqual("Mia, Leo and Sam", join_children(["Mia", "Leo", "Sam"], "English"))
        self.assertEqual("Mia、Leo 和 Sam", join_children(["Mia", "Leo", "Sam"], "Chinese"))

    def test_markdown_rendering_and_name_escaping(self):
        body = """Hi **{{ parent_first_name }}**,
1. First
2. Second

{% if child_count > 1 %}For {{ child_names }}{% endif %}

{{ review_link }}
Roger
Queensland Art School

<script>alert(1)</script>
[Unsafe](javascript:bad)
![Image](https://example.test/image)
"""
        subject, markup, plain, blanks = render_template("Hello {{ parent_first_name }}\n", body, {
            "parent_first_name": "A*_&<", "child_count": 2, "child_names": "Mia and Leo",
            "review_link": "https://example.test/review?one=1&two=2",
        })
        self.assertEqual("Hello A*_&<", subject)
        self.assertIn("<strong>A*_&amp;&lt;</strong>", markup)
        self.assertIn("<ol>", markup)
        self.assertIn("Roger<br", markup)
        self.assertIn('href="https://example.test/review?one=1&amp;two=2"', markup)
        self.assertIn("For Mia and Leo", markup)
        self.assertIn("A*_&<", plain)
        for forbidden in ("<script", "javascript:", "<img"):
            self.assertNotIn(forbidden, markup)
        self.assertFalse(blanks)

    def test_empty_outputs_are_named_and_can_have_a_default(self):
        _subject, _markup, _plain, blanks = render_template(
            "{{ parent_first_name | default('Family') }}", "{{ review_link }}",
            {"parent_first_name": "", "review_link": ""},
        )
        self.assertEqual(["review_link"], blanks)

    def test_template_validation_rejects_unknowns_and_unsafe_syntax(self):
        for source in ("{{ absent }}", "{{ extra.typo | default('safe') }}", "{{ frappe }}",
                       "{{ parent_first_name.__class__ }}", "{% if child_count %}"):
            with self.subTest(source=source), self.assertRaises(frappe.ValidationError):
                render_template("Hello", source, {})
