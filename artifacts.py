import io
import re
from pathlib import PurePosixPath
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile


WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
TYPES = "{http://schemas.openxmlformats.org/package/2006/content-types}"
REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"
MAX_REPORT_BYTES = 5 * 1024 * 1024
OFFICE_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument"
DOCX_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"


def document_root(content: bytes) -> ET.Element:
    if re.search(br"<!\s*(DOCTYPE|ENTITY)", content, re.IGNORECASE):
        raise ValueError("Word XML 含有禁止的外部实体。")
    root = ET.fromstring(content)
    if root.tag != WORD + "document" or root.find(WORD + "body") is None:
        raise ValueError("缺少 Word 正文。")
    if not any(item.text and item.text.strip() for item in root.iter(WORD + "t")):
        raise ValueError("Word 正文为空。")
    prohibited = {"altChunk", "object", "instrText", "fldSimple", "subDoc", "control"}
    if any(tag.tag.rsplit("}", 1)[-1] in prohibited for tag in root.iter()):
        raise ValueError("Word 包含需要外部访问或执行的内容。")
    return root


def package_word(document_xml: bytes) -> bytes:
    """Add the Word container around the document XML authored by Antigravity."""
    if len(document_xml) > MAX_REPORT_BYTES:
        raise ValueError("Word 正文超过大小限制。")
    document_root(document_xml)
    types = ET.Element(TYPES + "Types")
    ET.SubElement(types, TYPES + "Default", Extension="rels",
                  ContentType="application/vnd.openxmlformats-package.relationships+xml")
    ET.SubElement(types, TYPES + "Default", Extension="xml", ContentType="application/xml")
    ET.SubElement(types, TYPES + "Override", PartName="/word/document.xml", ContentType=DOCX_TYPE)
    rels = ET.Element(REL + "Relationships")
    ET.SubElement(rels, REL + "Relationship", Id="rId1", Type=OFFICE_REL, Target="word/document.xml")
    buf = io.BytesIO()
    with ZipFile(buf, "w", ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", ET.tostring(types, encoding="utf-8"))
        archive.writestr("_rels/.rels", ET.tostring(rels, encoding="utf-8"))
        archive.writestr("word/document.xml", document_xml)
    return buf.getvalue()


def validate_report(extension: str, data: bytes) -> None:
    if not data or len(data) > MAX_REPORT_BYTES:
        raise ValueError("报告为空或超出大小限制。")
    if extension == ".txt":
        text = data.decode("utf-8-sig").strip()
        if not text or "\x00" in text:
            raise ValueError("TXT 正文无效。")
        return
    if extension not in (".docx", ".zip"):
        raise ValueError("不支持此报告格式。")
    try:
        with ZipFile(io.BytesIO(data)) as archive:
            members = archive.infolist()
            if len(members) > 100 or sum(item.file_size for item in members) > 2 * MAX_REPORT_BYTES:
                raise ValueError("报告压缩包超过限制。")
            names = [item.filename for item in members]
            if len(set(names)) != len(names) or any(
                "\\" in name or ":" in name or PurePosixPath(name).is_absolute()
                or ".." in PurePosixPath(name).parts for name in names
            ):
                raise ValueError("报告中含有无效的内部路径。")
            if archive.testzip() is not None:
                raise ValueError("报告压缩包不完整。")
            if extension == ".zip":
                if names != ["report.txt"]:
                    raise ValueError("备用 ZIP 必须只包含 report.txt。")
                validate_report(".txt", archive.read("report.txt"))
                return
            if not {"[Content_Types].xml", "_rels/.rels", "word/document.xml"} <= set(names):
                raise ValueError("缺少 Word 必要组件。")
            document_root(archive.read("word/document.xml"))
            formats = ET.fromstring(archive.read("[Content_Types].xml"))
            if not any(item.get("PartName") == "/word/document.xml" and item.get("ContentType") == DOCX_TYPE
                       for item in formats):
                raise ValueError("报告正文类型无效。")
            for name in names:
                if name.startswith(("word/embeddings/", "word/activeX/")) or "vbaProject" in name:
                    raise ValueError("报告不得包含宏或嵌入式程序。")
                if name.endswith(".rels"):
                    relationships = ET.fromstring(archive.read(name))
                    if any(item.get("TargetMode", "").lower() == "external" for item in relationships):
                        raise ValueError("Word 含有外部资源链接。")
    except (BadZipFile, ET.ParseError, KeyError) as exc:
        raise ValueError("报告文件损坏。") from exc


def package_text(text: bytes) -> bytes:
    validate_report(".txt", text)
    buf = io.BytesIO()
    with ZipFile(buf, "w", ZIP_DEFLATED) as archive:
        archive.writestr("report.txt", text)
    return buf.getvalue()
