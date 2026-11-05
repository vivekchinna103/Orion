"""Render the source diagrams locally; never send repository content to a service."""
from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BUILD = ROOT / "docs/.build"
sys.path.insert(0, str(BUILD / "python"))
from playwright.sync_api import sync_playwright

THEME = {
    "startOnLoad": False,
    "securityLevel": "strict",
    "theme": "base",
    "fontFamily": "Segoe UI, Arial, sans-serif",
    "themeVariables": {
        "primaryColor": "#edf5ff", "primaryTextColor": "#12345b",
        "primaryBorderColor": "#4387ce", "lineColor": "#486581",
        "secondaryColor": "#f2f8ff", "tertiaryColor": "#ffffff",
        "fontSize": "18px", "actorBkg": "#edf5ff", "actorBorder": "#4387ce",
        "actorTextColor": "#12345b", "signalColor": "#486581",
        "signalTextColor": "#183b56", "noteBkgColor": "#f1f6fb",
        "noteTextColor": "#183b56", "noteBorderColor": "#b5cce3",
    },
    "flowchart": {"useMaxWidth": False, "htmlLabels": False, "nodeSpacing": 28, "rankSpacing": 45},
    "sequence": {"useMaxWidth": False, "wrap": True, "width": 125, "actorMargin": 30,
                 "messageFontSize": 17, "noteFontSize": 16, "actorFontSize": 18,
                 "diagramMarginX": 20, "diagramMarginY": 20},
    "er": {"useMaxWidth": False, "fontSize": 18},
}


def extract(path: Path, prefix: str):
    source = path.read_text(encoding="utf-8")
    result = []
    for index, match in enumerate(re.finditer(r"```mermaid\s*\n(.*?)\n```", source, re.S), 1):
        before = source[:match.start()]
        headings = re.findall(r"^#{2,3} (.+)$", before, re.M)
        diagram = match.group(1)
        # Mermaid sequence syntax treats literal semicolons as statement breaks.
        # Normalize prose punctuation without changing the Markdown source.
        if diagram.lstrip().startswith("sequenceDiagram"):
            diagram = diagram.replace(";", ",")
        result.append({"id": f"{prefix}-{index:02}", "title": headings[-1], "source": diagram})
    return result


def main():
    directory = BUILD / "diagrams"
    directory.mkdir(parents=True, exist_ok=True)
    records = extract(ROOT / "ARCHITECTURE.md", "architecture")
    records += extract(ROOT / "docs/tooling/workflow-panels.md", "detail")
    with sync_playwright() as p:
        browser = p.chromium.launch(
            executable_path=r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            headless=True,
        )
        page = browser.new_page(viewport={"width": 1900, "height": 1200}, device_scale_factor=2)
        page.set_content('<html><head><style>body{margin:0;background:white;}#diagram{display:inline-block;padding:16px;}</style></head><body><div id="diagram"></div></body></html>')
        page.add_script_tag(path=str(BUILD / "mermaid.min.js"))
        page.evaluate("config => mermaid.initialize(config)", THEME)
        for item in records:
            key = hashlib.sha256((item["source"] + json.dumps(THEME)).encode()).hexdigest()
            metadata = directory / f'{item["id"]}.json'
            if metadata.exists() and json.loads(metadata.read_text())["digest"] == key:
                item.update(json.loads(metadata.read_text()))
                print(f'Cached {item["id"]}', flush=True)
                continue
            rendered = page.evaluate("""async ({id, source}) => {
                document.getElementById('diagram').innerHTML = '';
                const {svg} = await mermaid.render('svg_' + id.replaceAll('-', '_'), source);
                document.getElementById('diagram').innerHTML = svg;
                const element = document.querySelector('#diagram svg');
                const box = element.viewBox.baseVal;
                element.style.maxWidth = 'none';
                element.style.width = box.width + 'px';
                element.style.height = box.height + 'px';
                const fonts = [...element.querySelectorAll('text')].map(e=>parseFloat(getComputedStyle(e).fontSize)).filter(Boolean);
                return {svg: element.outerHTML, width: box.width, height: box.height, min_font: Math.min(...fonts)};
            }""", item)
            svg_path = directory / f'{item["id"]}.svg'
            png_path = directory / f'{item["id"]}.png'
            svg_path.write_text(rendered.pop("svg"), encoding="utf-8")
            page.locator("#diagram svg").screenshot(path=str(png_path), timeout=30000)
            item.update(rendered, digest=key, png=str(png_path), svg=str(svg_path))
            metadata.write_text(json.dumps(item, indent=2), encoding="utf-8")
            print(f'Rendered {item["id"]}: {item["width"]:.0f} x {item["height"]:.0f}', flush=True)
        browser.close()
    (BUILD / "diagram-manifest.json").write_text(json.dumps(records, indent=2), encoding="utf-8")
    print(f"All {len(records)} diagrams rendered locally.", flush=True)


if __name__ == "__main__":
    main()
