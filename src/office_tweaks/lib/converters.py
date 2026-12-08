"""Преобразование PDF и DOCX с каскадом доступных конвертеров."""

from collections.abc import Callable, Iterable
from contextlib import suppress
from os import environ
from pathlib import Path
from shutil import move, which
from subprocess import run
from sys import platform
from tempfile import TemporaryDirectory

from docx import Document
from docx.document import Document as DocumentObject
from docx2pdf import convert as docx2pdf_convert
from fpdf import FPDF

from .exceptions import ConversionError

type ProgressCallback = Callable[[int, int], None]
type ConverterFunction = Callable[[Path], Path]


def _validate_source(source: Path, extension: str) -> Path:
    try:
        resolved = source.expanduser().resolve(strict=True)
    except OSError as error:
        raise ConversionError(
            f"Исходный документ недоступен: {source}: {error}"
        ) from error
    if not resolved.is_file() or resolved.suffix.casefold() != extension:
        raise ConversionError(f"Ожидался файл {extension}: {source}")
    return resolved


def _destination_for(source: Path, extension: str) -> Path:
    destination = source.with_suffix(extension)
    if not destination.exists():
        return destination
    counter = 1
    while True:
        candidate = source.with_name(f"{source.stem}_{counter}{extension}")
        if not candidate.exists():
            return candidate
        counter += 1


def convert_pdf_to_docx(source: Path) -> Path:
    """Конвертирует один PDF в DOCX рядом с исходным файлом."""
    try:
        from pdf2docx import Converter
    except ImportError as error:
        raise ConversionError(
            "Для конвертации PDF → DOCX требуется библиотека pdf2docx. "
            "Установите её командой: uv pip install pdf2docx"
        ) from error

    resolved = _validate_source(source, ".pdf")
    destination = _destination_for(resolved, ".docx")
    converter: Converter | None = None
    try:
        converter = Converter(str(resolved))
        converter.convert(str(destination))
    except Exception as error:
        with suppress(OSError):
            destination.unlink(missing_ok=True)
        raise ConversionError(
            f"Не удалось конвертировать {resolved}: {error}"
        ) from error
    finally:
        if converter is not None:
            converter.close()
    if not destination.is_file():
        raise ConversionError(f"Конвертер не создал файл {destination}")
    return destination


def _word_to_pdf(source: Path, destination: Path) -> Path:
    try:
        docx2pdf_convert(str(source), str(destination))
    except Exception as error:
        raise ConversionError(f"MS Word: {error}") from error
    if not destination.is_file():
        raise ConversionError("MS Word не создал PDF")
    return destination


def _libreoffice_to_pdf(source: Path, destination: Path, executable: str) -> Path:
    try:
        with TemporaryDirectory(prefix="office-tweaks-") as temporary_directory:
            result = run(
                [
                    executable,
                    "--headless",
                    "--convert-to",
                    "pdf",
                    "--outdir",
                    temporary_directory,
                    str(source),
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=120,
                check=False,
            )
            generated = Path(temporary_directory, f"{source.stem}.pdf")
            if result.returncode != 0 or not generated.is_file():
                details = (result.stderr or result.stdout).strip()
                raise ConversionError(f"LibreOffice: {details or 'PDF не создан'}")
            move(str(generated), str(destination))
    except ConversionError:
        raise
    except Exception as error:
        raise ConversionError(f"LibreOffice: {error}") from error
    return destination


def _find_unicode_font() -> Path | None:
    windows_directory = Path(environ.get("SystemRoot", "C:/Windows"), "Fonts")
    candidates = (
        windows_directory / "arial.ttf",
        Path("/System/Library/Fonts/Supplemental/Arial.ttf"),
        Path("/Library/Fonts/Arial.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
        Path("/usr/share/fonts/dejavu/DejaVuSans.ttf"),
        Path("/usr/local/share/fonts/DejaVuSans.ttf"),
    )
    return next((path for path in candidates if path.is_file()), None)


def _document_lines(document: DocumentObject) -> list[str]:
    lines = [paragraph.text for paragraph in document.paragraphs]
    lines.extend(
        cell.text
        for table in document.tables
        for row in table.rows
        for cell in row.cells
        if cell.text.strip()
    )
    return lines


def _python_to_pdf(source: Path, destination: Path) -> Path:
    font_path = _find_unicode_font()
    if font_path is None:
        raise ConversionError(
            "Python-fallback: не найден системный шрифт Arial или DejaVu"
        )
    try:
        document = Document(str(source))
        pdf = FPDF()
        pdf.set_auto_page_break(auto=True, margin=15)
        pdf.add_font("OfficeUnicode", "", str(font_path))
        pdf.set_font("OfficeUnicode", size=12)
        pdf.add_page()
        lines = _document_lines(document)
        for line in lines or ["Документ не содержит текста"]:
            pdf.multi_cell(0, 8, text=line or " ")
        pdf.output(str(destination))
    except Exception as error:
        raise ConversionError(f"Python-fallback: {error}") from error
    return destination


def convert_docx_to_pdf(source: Path) -> Path:
    """Конвертирует DOCX через Word, LibreOffice или Python-fallback."""
    resolved = _validate_source(source, ".docx")
    destination = _destination_for(resolved, ".pdf")
    reasons: list[str] = []
    methods: list[Callable[[], Path]] = []
    if platform in {"win32", "darwin"}:
        methods.append(lambda: _word_to_pdf(resolved, destination))
    soffice = which("soffice")
    if soffice is not None:
        methods.append(lambda: _libreoffice_to_pdf(resolved, destination, soffice))
    methods.append(lambda: _python_to_pdf(resolved, destination))

    for method in methods:
        try:
            return method()
        except ConversionError as error:
            reasons.append(str(error))
            with suppress(OSError):
                destination.unlink(missing_ok=True)
    raise ConversionError(
        f"Не удалось конвертировать {resolved}. " + " | ".join(reasons)
    )


def _convert_many(
    sources: Iterable[Path],
    converter: ConverterFunction,
    progress: ProgressCallback | None,
) -> list[Path]:
    paths = tuple(sources)
    converted: list[Path] = []
    for source in paths:
        converted.append(converter(source))
        if progress is not None:
            progress(len(converted), len(paths))
    return converted


def convert_pdfs_to_docx(
    sources: Iterable[Path], progress: ProgressCallback | None = None
) -> list[Path]:
    """Пакетно конвертирует PDF и сообщает текущий индекс и общее число."""
    return _convert_many(sources, convert_pdf_to_docx, progress)


def convert_docx_to_pdfs(
    sources: Iterable[Path], progress: ProgressCallback | None = None
) -> list[Path]:
    """Пакетно конвертирует DOCX и сообщает текущий индекс и общее число."""
    return _convert_many(sources, convert_docx_to_pdf, progress)
