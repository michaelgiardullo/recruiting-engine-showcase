from io import BytesIO
from pathlib import Path
import shutil
import subprocess
import tempfile
from docx import Document
from pypdf import PdfReader

MAX_FILE = 20 * 1024 * 1024


def extract_text(filename: str, data: bytes) -> str:
    if len(data) > MAX_FILE:
        raise ValueError('File exceeds the 20 MB upload limit')
    ext = Path(filename).suffix.lower()
    if ext == '.pdf':
        reader = PdfReader(BytesIO(data))
        if reader.is_encrypted:
            raise ValueError('Upload an unlocked PDF')
        text = '\n'.join(page.extract_text() or '' for page in reader.pages)
    elif ext == '.docx':
        doc = Document(BytesIO(data))
        lines = [p.text for p in doc.paragraphs]
        for table in doc.tables:
            lines.extend(' | '.join(cell.text for cell in row.cells) for row in table.rows)
        text = '\n'.join(lines)
    elif ext == '.doc':
        # macOS ships textutil; antiword is an optional Linux alternative.
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'document.doc'
            path.write_bytes(data)
            if shutil.which('textutil'):
                command = ['textutil', '-convert', 'txt', '-stdout', str(path)]
            elif shutil.which('antiword'):
                command = ['antiword', str(path)]
            else:
                raise ValueError('Legacy .doc requires macOS textutil or antiword; alternatively save as .docx')
            result = subprocess.run(command, capture_output=True, timeout=30, check=True)
            text = result.stdout.decode('utf-8', errors='replace')
    elif ext in {'.txt', '.md', '.text', '.csv', '.rtf'}:
        if ext == '.rtf':
            if not shutil.which('textutil'):
                raise ValueError('Save RTF as TXT or DOCX, or use macOS textutil')
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / 'document.rtf'; path.write_bytes(data)
                text = subprocess.run(['textutil', '-convert', 'txt', '-stdout', str(path)], capture_output=True, timeout=30, check=True).stdout.decode('utf-8')
        else:
            for encoding in ('utf-8-sig', 'utf-16' if data.startswith((b'\xff\xfe', b'\xfe\xff')) else 'cp932', 'cp1252'):
                try:
                    text = data.decode(encoding); break
                except UnicodeError:
                    continue
            else:
                raise ValueError('Text encoding not recognised; save as UTF-8')
    else:
        raise ValueError('Supported formats: PDF, DOCX, DOC, TXT, MD, CSV, RTF')
    if not text.strip():
        raise ValueError('No selectable text found; scanned PDFs need OCR before upload')
    return text.strip()
