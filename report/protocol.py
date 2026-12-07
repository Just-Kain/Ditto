"""Заполнение протокола Word по выбранным работам."""
import re
from datetime import date
from io import BytesIO
from pathlib import Path
from xml.dom import minidom
from zipfile import ZipFile, ZIP_DEFLATED

TEMPLATE = Path(__file__).with_name("protocol_template.docx")
W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def protocol_docx(sections):
    output = BytesIO()
    with ZipFile(TEMPLATE) as template, ZipFile(output, "w", ZIP_DEFLATED) as result:
        document = minidom.parseString(template.read("word/document.xml"))
        rels_file = "word/_rels/document.xml.rels"
        rels = minidom.parseString(template.read(rels_file))
        for text in document.getElementsByTagName("w:t"):
            if text.firstChild and text.firstChild.data == "{date}":
                text.firstChild.data = date.today().strftime("%d.%m.%Y")
        sample = document.getElementsByTagName("w:tr")[1]
        table = sample.parentNode
        table.removeChild(sample)
        body = table.parentNode
        index = 0
        contest_tables = {}
        for works in sections:
            contest = works[0][0]["contest_id"]
            if contest not in contest_tables:
                if contest_tables:
                    body.insertBefore(document.createElementNS(W, "w:p"), table)
                contest_tables[contest] = table.cloneNode(True)
                body.insertBefore(contest_tables[contest], table)
            section_table = contest_tables[contest]
            for position, (work, url) in enumerate(works):
                index += 1
                row = sample.cloneNode(True)
                section_table.appendChild(row)
                values = [work["author_name"] or "Имя не указано", url,
                          work["code"] or "Исходный код отсутствует", "Задача " + work["problem_index"]]
                for cell, value in zip(row.getElementsByTagName("w:tc"), values):
                    borders = document.createElementNS(W, "w:tcBorders")
                    cell.getElementsByTagName("w:tcPr")[0].appendChild(borders)
                    for side, outer in [("top", position == 0), ("bottom", position == len(works) - 1)]:
                        edge = document.createElementNS(W, "w:" + side)
                        edge.setAttributeNS(W, "w:val", "single" if outer else "nil")
                        if outer:
                            edge.setAttributeNS(W, "w:sz", "4")
                        borders.appendChild(edge)
                    text = cell.getElementsByTagName("w:t")[0]
                    run = text.parentNode
                    run.removeChild(text)
                    clean = re.sub(r"[^\x09\x0a\x0d\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]", "", value)
                    for n, line in enumerate(clean.expandtabs(4).splitlines() or [""]):
                        if n:
                            run.appendChild(document.createElementNS(W, "w:br"))
                        part = text.cloneNode(False)
                        part.setAttribute("xml:space", "preserve")
                        part.appendChild(document.createTextNode(line))
                        run.appendChild(part)
                run = row.getElementsByTagName("w:tc")[1].getElementsByTagName("w:r")[0]
                link = document.createElementNS(W, "w:hyperlink")
                rid = f"workLink{index}"
                link.setAttributeNS(R, "r:id", rid)
                run.parentNode.replaceChild(link, run)
                link.appendChild(run)
                rel = rels.createElement("Relationship")
                for key, value in {"Id": rid, "Type": R + "/hyperlink", "Target": url, "TargetMode": "External"}.items():
                    rel.setAttribute(key, value)
                rels.documentElement.appendChild(rel)
        body.removeChild(table)
        for entry in template.namelist():
            if entry not in ("word/document.xml", rels_file):
                result.writestr(entry, template.read(entry))
        result.writestr("word/document.xml", document.toxml(encoding="UTF-8"))
        result.writestr(rels_file, rels.toxml(encoding="UTF-8"))
    return output.getvalue()
