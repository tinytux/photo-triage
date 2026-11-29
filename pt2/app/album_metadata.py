"""Update one album asset's XMP without rewriting the original media."""
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from xml.dom import minidom
from xml.parsers.expat import ExpatError

from . import albums, publish

RDF = albums.RDF[1:-1]
XMP = albums.XMP[1:-1]
DC, LR = (tag[1:tag.index("}")] for tag in albums.SUBJECTS)


def add(parent, namespace, prefix, local):
    element = parent.ownerDocument.createElementNS(namespace, f"{prefix}:{local}")
    element.setAttribute(f"xmlns:{prefix}", namespace)
    parent.appendChild(element)
    return element


def set_rating(doc, description, rating):
    elements = doc.getElementsByTagNameNS(XMP, "Rating")
    for element in elements:
        for child in list(element.childNodes):
            element.removeChild(child)
        element.appendChild(doc.createTextNode(str(rating)))
    attributes = [node.getAttributeNodeNS(XMP, "Rating") for node in doc.getElementsByTagName("*")
                  if node.hasAttributeNS(XMP, "Rating")]
    for attribute in attributes:
        attribute.value = str(rating)
    if not elements and not attributes:
        add(description, XMP, "xmp", "Rating").appendChild(doc.createTextNode(str(rating)))


def set_favorite(doc, description, favorite):
    subjects = list(doc.getElementsByTagNameNS(DC, "subject"))
    if favorite and not subjects:
        subjects.append(add(description, DC, "dc", "subject"))
    subjects.extend(doc.getElementsByTagNameNS(LR, "hierarchicalSubject"))
    for subject in subjects:
        matches = [li for li in subject.getElementsByTagNameNS(RDF, "li")
                   if "".join(n.data for n in li.childNodes if n.nodeType in (n.TEXT_NODE, n.CDATA_SECTION_NODE)) == "Favorite"]
        if not favorite:
            for li in matches:
                li.parentNode.removeChild(li)
        elif not matches:
            containers = [c for c in subject.childNodes if c.namespaceURI == RDF and c.localName in ("Bag", "Seq")]
            bag = containers[0] if containers else add(subject, RDF, "rdf", "Bag")
            add(bag, RDF, "rdf", "li").appendChild(doc.createTextNode("Favorite"))


def update(path: Path, expected_version, change):
    if albums.version(path, path.stat()) != expected_version:
        raise ValueError("The archive item changed. Refresh the gallery before editing.")
    appended = path.with_name(path.name + ".xmp")
    stem = path.with_suffix(".xmp")
    source = appended if os.path.lexists(appended) or not os.path.lexists(stem) else stem
    if source.is_symlink() or (source.exists() and not source.is_file()):
        raise ValueError("The XMP sidecar is not a regular file.")
    target = source
    if source == stem and any(p != path and p.stem == path.stem and p.suffix.lower() in albums.MEDIA
                              for p in path.parent.iterdir()):
        # A legacy stem sidecar may describe a JPEG and a video or RAW. Keep the
        # shared original and give the edited asset its own complete sidecar.
        target = appended

    try:
        payload = source.read_bytes() if source.exists() else publish.sidecar(0, False)
        doc = minidom.parseString(payload)
    except ExpatError as exc:
        raise ValueError("Could not read the XMP sidecar. Its contents have been preserved.") from exc
    descriptions = doc.getElementsByTagNameNS(RDF, "Description")
    if not descriptions:
        raise ValueError("No RDF description found in the XMP sidecar.")
    if "rating" in change:
        set_rating(doc, descriptions[0], change["rating"])
    else:
        set_favorite(doc, descriptions[0], change["favorite"])

    with NamedTemporaryFile(dir=path.parent, prefix=".pt2-xmp-", delete=False) as output:
        temporary = Path(output.name)
        try:
            mode = source.stat().st_mode if source.exists() else path.stat().st_mode
            os.fchmod(output.fileno(), mode & 0o777)
            output.write(doc.toxml(encoding="utf-8"))
            output.flush()
            os.fsync(output.fileno())
            os.replace(temporary, target)
            publish.sync_dir(path.parent)
        finally:
            temporary.unlink(missing_ok=True)
    return albums.metadata(path)
