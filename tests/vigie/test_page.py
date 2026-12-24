"""The panel page assembled from www/panel.html, www/panel.css and www/js/*.js (core/page.py)."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from vigie_core import page  # noqa: E402 - loaded by conftest.py

WWW = Path(__file__).resolve().parents[2] / "custom_components" / "vigie_alarm" / "www"


def test_the_real_page_is_one_style_and_one_script():
    html = page.assemble_page(WWW)
    assert "<!-- include" not in html
    assert html.count("<style>") == 1 and html.count("<script>") == 1
    assert html.index("</style>") < html.index("<script>") < html.index("</script>")
    for f in ("function render", "function openZoom", "--bg:"):  # one of each part
        assert f in html


def test_includes_are_replaced_in_place(tmp_path):
    (tmp_path / "js").mkdir()
    (tmp_path / "a.css").write_text("x {}\n")
    (tmp_path / "js" / "b.js").write_text("const b = 1;\n")
    (tmp_path / "panel.html").write_text("<style>\n<!-- include a.css -->\n</style>\n<script>\n"
                                         "  <!-- include js/b.js -->\n</script>\n")
    assert page.assemble_page(tmp_path) == "<style>\nx {}\n</style>\n<script>\nconst b = 1;\n</script>\n"


def test_includes_stay_inside_www(tmp_path):
    (tmp_path / "www").mkdir()
    (tmp_path / "secret.txt").write_text("no")
    (tmp_path / "www" / "panel.html").write_text("<!-- include ../secret.txt -->\n")
    with pytest.raises(ValueError):
        page.assemble_page(tmp_path / "www")


def test_every_script_is_included_once():
    html = (WWW / "panel.html").read_text("utf-8")
    included = page.INCLUDE_RE.findall(html)
    scripts = sorted(f"js/{p.name}" for p in (WWW / "js").glob("*.js"))
    assert sorted(i for i in included if i.startswith("js/")) == scripts
    assert included[-1] == "js/boot.js"  # the start runs once everything is defined


def _syntax_error(www, tmp_path):
    """node's complaint about the assembled page's script, "" when it has none."""
    found = re.search(r"<script>\n(.*)</script>", page.assemble_page(www), re.DOTALL)
    assert found
    script = tmp_path / "page.js"
    script.write_text(found.group(1), "utf-8")
    return subprocess.run(["node", "--check", str(script)], capture_output=True, text=True, timeout=20).stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_the_assembled_script_is_valid(tmp_path):
    """The files share one scope: a name declared in two of them passes file by file, and blanks the panel."""
    assert _syntax_error(WWW, tmp_path) == ""
    www = tmp_path / "www"
    shutil.copytree(WWW, www)
    for f in ("core.js", "boot.js"):
        with (www / "js" / f).open("a", encoding="utf-8") as js:
            js.write("\nconst declaredTwice = 1;\n")
    assert "declaredTwice" in _syntax_error(www, tmp_path)
