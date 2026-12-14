"""Prepare the classic Metrics renders for the profile, one card at a time."""

import base64
import re
import sys
from io import BytesIO
from pathlib import Path

from lxml import etree
from PIL import Image


NS = {"s": "http://www.w3.org/2000/svg", "h": "http://www.w3.org/1999/xhtml"}
CSS = Path(__file__).with_name("profile.css").read_text(encoding="utf-8")
INVALID = re.compile(r"\b(?:NaN|Infinity|undefined)\b")

# A successful action can still produce a title with no data, or a plugin error.
# Require actual content from the expected section of each card.
CONTENT = {
    "github-metrics.svg": ("h:h1", "h:span[@class='no-wrap']"),
    "github-metrics-languages.svg": ("h:div[@class='field language details']/h:small",),
    "github-metrics-habits.svg": ("h:ul[@class='facts']/h:li",),
    "github-metrics-notable.svg": ("h:span[@class='name']",),
    "github-metrics-reactions.svg": ("h:span[@class='title nowrap']",),
}


def fix_followup(root):
    for mask_id in ("issues-bar", "pr-bar"):
        mask = root.find(f".//s:mask[@id='{mask_id}']", NS)
        if mask is None:
            raise ValueError(f"missing {mask_id}")
        for rect in mask.getparent().findall("s:rect", NS):
            # Metrics uses the issues mask for both charts and divides by zero
            # when a repository has no issues or no pull requests.
            rect.set("mask", f"url(#{mask_id})")
            if rect.get("x") == "NaN" and rect.get("width") == "0":
                rect.set("x", "0")


def shrink_avatar(img):
    # Inline avatars must work inside an <img> without external requests.
    prefix, data = img.get("src", "").split(",", 1)
    if not prefix.startswith("data:image/") or not prefix.endswith(";base64"):
        raise ValueError("expected an embedded avatar")
    with Image.open(BytesIO(base64.b64decode(data, validate=True))) as avatar:
        size = 3 * int(img.get("width", "0"))
        if max(avatar.size) <= size:
            return
        avatar.thumbnail((size, size), Image.Resampling.LANCZOS)
        output = BytesIO()
        avatar.save(output, format="PNG")
        img.set("src", "data:image/png;base64," + base64.b64encode(output.getvalue()).decode())


def prepare(filename, data):
    root = etree.fromstring(data, parser=etree.XMLParser(resolve_entities=False))
    body = root.find("s:foreignObject", NS)
    width = int(root.get("width", "0"))
    height = int(root.get("height", "0"))
    if root.tag != etree.QName(NS["s"], "svg") or body is None or height <= 0:
        raise ValueError("unexpected SVG layout")
    wrapper = body.find("h:div", NS)
    if width not in (480, 488) or wrapper is None:
        raise ValueError("unexpected SVG layout")
    if any("error" in el.get("class", "").split() for el in body.iter()):
        raise ValueError("plugin rendered an error")

    if filename == "github-metrics.svg":
        fix_followup(root)
        for footer in body.findall(".//h:footer", NS):
            footer.getparent().remove(footer)
        wrapper.set("class", "items-wrapper panel overview")
    elif filename == "github-metrics-notable.svg":
        # Render one project per row, with its owner as secondary text.
        names = body.findall(".//h:span[@class='name']", NS)
        for name in names:
            owner, _, repo = (name.text or "").partition("/")
            if repo:
                project = etree.Element(etree.QName(NS["h"], "strong"))
                project.text = repo
                name.addprevious(project)
                name.text = owner
        height = 40 + 32 * len(names)
    elif filename == "github-metrics-habits.svg":
        facts = body.find(".//h:ul[@class='facts']", NS)
        if facts is not None and not len(facts):
            item = etree.SubElement(facts, etree.QName(NS["h"], "li"))
            item.text = "No push data available for the last 30 days."
            height = max(height, 60)

    for selector in CONTENT[filename]:
        nodes = body.findall(f".//{selector}", NS)
        if not nodes or any(not "".join(node.itertext()).strip() for node in nodes):
            raise ValueError(f"missing data: {selector}")
    for node in body.iter():
        if any(INVALID.search(v) for k, v in node.attrib.items() if k != "src"):
            raise ValueError("invalid SVG attribute")
    if INVALID.search(" ".join(body.itertext())):
        raise ValueError("invalid metric")

    for img in body.findall(".//h:img", NS):
        shrink_avatar(img)

    root.set("height", str(height))
    root.set("viewBox", f"0 0 {width} {height}")
    style = root.find("s:style[@id='profile']", NS)
    if style is None:
        style = etree.Element(etree.QName(NS["s"], "style"), id="profile")
        style.tail = "\n    "
        body.addprevious(style)
    style.text = "\n" + CSS
    return root


def compose_panels(overview, cards):
    """Keep the individual renders as fallbacks, but let GitHub wrap two equal columns."""
    details = etree.Element(overview.tag, nsmap=overview.nsmap)
    stack = etree.Element(etree.QName(NS["h"], "div"), nsmap={None: NS["h"]})
    stack.set("class", "panel details")
    height = 0
    for card in cards:
        height += int(card.get("height"))
        # Only the template stylesheet is local to a card. Apply our theme once.
        details.append(card.find("s:style", NS))
        stack.append(card.find("s:foreignObject/h:div", NS))

    style = etree.SubElement(details, etree.QName(NS["s"], "style"), id="profile")
    style.text = "\n" + CSS
    etree.SubElement(details, etree.QName(NS["s"], "foreignObject")).append(stack)

    # Use explicit pixel sizes for WebKit and a 4px gutter on every edge.
    height = max(480, height)
    for panel in (overview, details):
        panel.set("width", "488")
        panel.set("height", str(height + 8))
        panel.set("viewBox", f"-4 -4 488 {height + 8}")
        body = panel.find("s:foreignObject", NS)
        body.set("width", "480")
        body.set("height", str(height))
        frame = panel.find("s:rect[@class='frame']", NS)
        if frame is None:
            frame = etree.Element(etree.QName(NS["s"], "rect"), width="480")
            frame.set("class", "frame")
            body.addprevious(frame)
        frame.set("rx", "0")
        frame.set("height", str(height))
    return details


def save(filename, root):
    Path(filename).write_bytes(etree.tostring(root, encoding="utf-8") + b"\n")


def main(renders):
    failed = False
    cards = {}
    for filename in CONTENT:
        try:
            card = prepare(filename, (renders / filename).read_bytes())
        except (OSError, ValueError, etree.XMLSyntaxError) as error:
            print(f"::error file={filename}::Keeping previous card: {error}")
            failed = True
            card = etree.parse(filename).getroot()
        cards[filename] = card
        if filename != "github-metrics.svg":
            save(filename, card)
    overview = cards.pop("github-metrics.svg")
    details = compose_panels(overview, cards.values())
    save("github-metrics.svg", overview)
    save("github-metrics-details.svg", details)
    return int(failed)


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
