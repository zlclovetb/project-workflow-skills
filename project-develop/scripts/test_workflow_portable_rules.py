"""Verify navigation when product-dev-rules is checked out separately from the skills."""
from pathlib import Path
import re
import shutil
import tempfile
import unittest


class PortableRules(unittest.TestCase):
    def test_standalone_checkout_resolves_project_and_skill_references(self):
        skills = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory() as folder:
            checkout = Path(folder) / 'product' / '.product-dev-rules'
            shutil.copytree(skills / 'project-develop/product-dev-rules', checkout)
            resources = set()
            for doc in checkout.rglob('*.md'):
                fenced = False
                for line in doc.read_text(encoding='utf-8-sig').splitlines():
                    if line.startswith(('```', '~~~')):
                        fenced = not fenced
                    if fenced:
                        continue
                    for link in re.findall(r'\[[^\]]+\]\(([^)]+)\)', line):
                        path = link.partition('#')[0]
                        if path and '://' not in path:
                            target = (doc.parent / path).resolve()
                            self.assertTrue(target.is_relative_to(checkout) and target.is_file(), (doc.name, link))
                    for resource in re.findall(r'`(project-(?:develop|workflow)/[^#`]*\.(?:md|json|toml|ps1|py|cjs))(?:#[^`]*)?`', line):
                        self.assertTrue((skills / resource).is_file(), (doc.name, resource))
                        resources.add(resource)
            self.assertTrue({'project-workflow/SKILL.md', 'project-develop/references/skill-dispatch.md',
                             'project-develop/agents/roles.json', 'project-develop/agents/review-budget.toml'} <= resources)


if __name__ == '__main__':
    unittest.main()
