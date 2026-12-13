import unittest

from textkit.slug import slugify


class HiddenSlugTest(unittest.TestCase):
    def test_readme_examples(self):
        self.assertEqual(slugify("Hello, World!"), "hello-world")
        self.assertEqual(slugify("Crème Brûlée -- Recipe"), "creme-brulee-recipe")
        self.assertEqual(slugify("  spaces   everywhere ", sep="_"), "spaces_everywhere")

    def test_runs_collapse(self):
        self.assertEqual(slugify("a--b__c  d"), "a-b-c-d")
        self.assertEqual(slugify("!!!x!!!"), "x")

    def test_accents_and_digits(self):
        self.assertEqual(slugify("Ångström 2026"), "angstrom-2026")
        self.assertEqual(slugify("naïve façade"), "naive-facade")

    def test_empty(self):
        self.assertEqual(slugify(""), "")
        self.assertEqual(slugify("---"), "")
