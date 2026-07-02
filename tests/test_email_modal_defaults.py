import subprocess
import textwrap
import unittest
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
APP_JS = PROJECT_ROOT / "static" / "js" / "app.js"


class EmailModalDefaultsTest(unittest.TestCase):
    def test_open_email_check_modal_defaults_to_today(self):
        node_script = textwrap.dedent(
            f"""
            const fs = require('fs');
            const vm = require('vm');

            const source = fs.readFileSync({str(APP_JS)!r}, 'utf8');

            const elements = {{
              emailCheckModal: {{
                classList: {{
                  add() {{}},
                  remove() {{}},
                  contains() {{ return false; }},
                  toggle() {{}},
                }},
              }},
              emailSinceDate: {{ value: '' }},
              toastContainer: {{ appendChild() {{}} }},
              sidebar: {{
                classList: {{
                  add() {{}},
                  remove() {{}},
                  contains() {{ return false; }},
                  toggle() {{}},
                }},
              }},
            }};

            const RealDate = Date;
            class FakeDate extends RealDate {{
              constructor(...args) {{
                if (args.length === 0) {{
                  super('2026-06-30T10:00:00');
                }} else {{
                  super(...args);
                }}
              }}
              static now() {{
                return new RealDate('2026-06-30T10:00:00').getTime();
              }}
            }}

            const context = {{
              console,
              setTimeout: () => {{}},
              clearTimeout: () => {{}},
              Date: FakeDate,
              fetch: () => Promise.resolve({{ json: () => Promise.resolve({{ success: true }}) }}),
              location: {{ reload() {{}} }},
              document: {{
                addEventListener() {{}},
                querySelector() {{ return null; }},
                querySelectorAll() {{ return []; }},
                createElement() {{
                  return {{ className: '', textContent: '', parentNode: null }};
                }},
                getElementById(id) {{
                  return elements[id];
                }},
              }},
            }};

            vm.createContext(context);
            vm.runInContext(source, context);
            context.openEmailCheckModal();
            process.stdout.write(elements.emailSinceDate.value);
            """
        )

        result = subprocess.run(
            ["node", "-e", node_script],
            capture_output=True,
            text=True,
            check=True,
        )

        self.assertEqual(result.stdout.strip(), "2026-06-30")


if __name__ == "__main__":
    unittest.main()
