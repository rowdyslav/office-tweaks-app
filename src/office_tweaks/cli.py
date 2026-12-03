"""Плоский пакетный CLI Office_Tweaks на Cyclopts."""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from functools import partial
from logging import getLogger
from pathlib import Path
from sys import exit
from time import perf_counter
from typing import Annotated, Literal

from cyclopts import App, Group, Parameter, Token
from cyclopts.validators import LimitedChoice, Number
from rich.console import Console
from rich.progress import track
from rich.table import Table

from .lib.compressor import compress_image
from .lib.converters import convert_docx_to_pdf, convert_pdf_to_docx
from .lib.exceptions import OfficeTweaksError
from .lib.fs import DeletionPreview, FileCriterion, delete_files, find_files
from .lib.utils import configure_logging, create_backups
from .tui import main as tui_main

type FileOperation = Callable[[Path], Path]
type FileSelection = Path | Literal["all"] | None
type DeleteMode = Literal["startswith", "endswith", "contains", "extension"] | None

OPERATIONS = Group("Операции", validator=LimitedChoice(max=1))
CLI_IMAGE_EXTENSIONS = frozenset({".jpeg", ".jpg", ".png", ".gif"})
EXPECTED_ERRORS = (
    OfficeTweaksError,
    FileNotFoundError,
    PermissionError,
    ValueError,
    ImportError,
    OSError,
)

console = Console()
error_console = Console(stderr=True)
app = App(
    name="office-tweaks",
    help="Office_Tweaks: пакетные файловые операции или интерактивный TUI.",
    version="2.0.0",
    help_format="rich",
)


@dataclass(frozen=True, slots=True)
class BatchSummary:
    """Структурированный результат одной пакетной операции."""

    mode: str
    target: Path
    total: int
    succeeded: int
    failed: int
    elapsed: float
    saved_bytes: int | None = None

    @property
    def processed(self) -> int:
        """Возвращает число обработанных файлов."""
        return self.succeeded + self.failed


def _file_selection_converter(
    type_: type, tokens: tuple[Token, ...]
) -> Path | Literal["all"]:
    """Преобразует all в литерал, а остальные значения в Path."""
    value = tokens[-1].value
    if value is None:
        raise ValueError("Ожидался путь к файлу или all")
    return "all" if value == "all" else Path(value)


def _validate_file(path: Path, extensions: frozenset[str]) -> Path:
    """Проверяет существование обычного файла и его расширение."""
    if not path.exists():
        raise FileNotFoundError(f"Файл не существует: {path}")
    if not path.is_file():
        raise ValueError(f"Путь не является файлом: {path}")
    if path.suffix.casefold() not in extensions:
        expected = ", ".join(sorted(extensions))
        raise ValueError(
            f"Неподдерживаемое расширение {path.suffix}: ожидалось {expected}"
        )
    return path


def _validate_directory(path: Path | None, option: str) -> Path:
    """Проверяет наличие и доступность переданного каталога."""
    if path is None:
        raise ValueError(f"Для этой операции требуется {option}")
    if not path.exists():
        raise FileNotFoundError(f"Каталог не существует: {path}")
    if not path.is_dir():
        raise ValueError(f"Путь не является каталогом: {path}")
    return path


def _select_sources(
    selection: Path | Literal["all"],
    workdir: Path | None,
    extensions: frozenset[str],
) -> tuple[tuple[Path, ...], Path]:
    """Возвращает файлы одиночной или пакетной операции и их цель."""
    if selection == "all":
        directory = _validate_directory(workdir, "--workdir при выборе all")
        sources = tuple(
            sorted(
                (
                    path
                    for path in directory.iterdir()
                    if path.is_file() and path.suffix.casefold() in extensions
                ),
                key=lambda path: path.name.casefold(),
            )
        )
        if not sources:
            raise ValueError(f"В каталоге {directory} нет подходящих файлов")
        return sources, directory
    source = _validate_file(selection, extensions)
    return (source,), source


def _backup_sources(sources: Iterable[Path], enabled: bool) -> int:
    """Создаёт резервные копии при включённом флаге backup."""
    paths = tuple(sources)
    return len(create_backups(paths)) if enabled else 0


def _process_files(
    sources: tuple[Path, ...],
    operation: FileOperation,
    description: str,
    measure_savings: bool = False,
) -> tuple[int, int, int]:
    """Обрабатывает файлы независимо и подсчитывает успехи, ошибки и экономию."""
    logger = getLogger("office_tweaks.cli")
    logger.info("Начата операция: %s; файлов: %d", description, len(sources))
    succeeded = 0
    failed = 0
    saved_bytes = 0
    for source in track(sources, description=description, console=console):
        try:
            destination = operation(source)
            if measure_savings:
                saved_bytes += source.stat().st_size - destination.stat().st_size
        except EXPECTED_ERRORS as error:
            failed += 1
            logger.error("Ошибка обработки %s: %s", source, error)
            error_console.print(f"[red]Ошибка:[/red] {source}: {error}")
        else:
            succeeded += 1
            logger.info("Обработан файл: %s -> %s", source, destination)
    return succeeded, failed, saved_bytes


def _run_document_conversion(
    selection: Path | Literal["all"],
    workdir: Path | None,
    extensions: frozenset[str],
    operation: FileOperation,
    mode: str,
    backup: bool,
    started: float,
) -> BatchSummary:
    """Выполняет конвертацию документов через существующий конвертер."""
    sources, target = _select_sources(selection, workdir, extensions)
    backups = _backup_sources(sources, backup)
    succeeded, failed, _ = _process_files(sources, operation, mode)
    getLogger("office_tweaks.cli").info("Создано резервных копий: %d", backups)
    return BatchSummary(
        mode, target, len(sources), succeeded, failed, perf_counter() - started
    )


def _run_compression(
    selection: Path | Literal["all"],
    workdir: Path | None,
    quality: int | None,
    backup: bool,
    started: float,
) -> BatchSummary:
    """Выполняет сжатие изображений и суммирует сэкономленное место."""
    if quality is None:
        raise ValueError("Для --compress-images требуется --quality от 1 до 100")
    sources, target = _select_sources(selection, workdir, CLI_IMAGE_EXTENSIONS)
    backups = _backup_sources(sources, backup)
    operation = partial(compress_image, quality=quality)
    succeeded, failed, saved_bytes = _process_files(
        sources, operation, "Сжатие изображений", measure_savings=True
    )
    getLogger("office_tweaks.cli").info("Создано резервных копий: %d", backups)
    return BatchSummary(
        "Сжатие изображений",
        target,
        len(sources),
        succeeded,
        failed,
        perf_counter() - started,
        saved_bytes,
    )


def _run_delete(
    mode: DeleteMode,
    pattern: str | None,
    directory: Path | None,
    backup: bool,
    started: float,
) -> BatchSummary:
    """Выполняет неинтерактивное удаление после предварительного поиска."""
    if mode is None or pattern is None or directory is None:
        raise ValueError(
            "Для --delete требуются --delete-mode, --delete-pattern и --delete-dir"
        )
    target = _validate_directory(directory, "--delete-dir")
    criteria = {
        "startswith": FileCriterion.PREFIX,
        "endswith": FileCriterion.SUFFIX,
        "contains": FileCriterion.CONTAINS,
        "extension": FileCriterion.EXTENSION,
    }
    preview = find_files(target, criteria[mode], pattern)
    console.print(
        f"Найдено файлов: {len(preview.files)}; размер: {preview.total_size} байт"
    )
    _backup_sources((info.path for info in preview.files), backup)
    logger = getLogger("office_tweaks.cli")
    logger.info("Начато CLI-удаление в %s; файлов: %d", target, len(preview.files))
    succeeded = 0
    failed = 0
    for info in track(preview.files, description="Удаление файлов", console=console):
        single_preview = DeletionPreview(target, (info,), info.size)
        try:
            results = delete_files(single_preview)
        except EXPECTED_ERRORS as error:
            failed += 1
            logger.error("Ошибка удаления %s: %s", info.path, error)
            error_console.print(f"[red]Ошибка:[/red] {info.path}: {error}")
        else:
            succeeded += len(results)
            for result in results:
                logger.info(result.status)
    return BatchSummary(
        "Удаление файлов",
        target,
        len(preview.files),
        succeeded,
        failed,
        perf_counter() - started,
    )


def _print_summary(summary: BatchSummary) -> None:
    """Выводит итоговую таблицу и записывает её в журнал."""
    table = Table(title="Сводка операции", show_header=False)
    table.add_column("Параметр", style="cyan")
    table.add_column("Значение", style="green")
    table.add_row("Режим", summary.mode)
    table.add_row("Целевой путь", str(summary.target))
    table.add_row("Прогресс", f"{summary.processed}/{summary.total}")
    table.add_row("Успешно", str(summary.succeeded))
    table.add_row("Ошибки", str(summary.failed))
    if summary.saved_bytes is not None:
        saved_mebibytes = summary.saved_bytes / (1024 * 1024)
        table.add_row("Сэкономлено", f"{saved_mebibytes:.2f} МиБ")
    table.add_row("Общее время", f"{summary.elapsed:.2f} с")
    console.print(table)
    getLogger("office_tweaks.cli").info(
        "Операция завершена: %s; цель=%s; успешно=%d; ошибки=%d; время=%.2f с",
        summary.mode,
        summary.target,
        summary.succeeded,
        summary.failed,
        summary.elapsed,
    )


def _auxiliary_options_used(
    workdir: Path | None,
    quality: int | None,
    delete_mode: DeleteMode,
    delete_pattern: str | None,
    delete_dir: Path | None,
    backup: bool,
) -> bool:
    """Определяет, переданы ли параметры, требующие пакетной операции."""
    return any((workdir, quality, delete_mode, delete_pattern, delete_dir, backup))


@app.default
def default_command(
    interactive: Annotated[
        bool, Parameter(name=("-i", "--interactive"), group=OPERATIONS)
    ] = False,
    pdf2docx: Annotated[
        FileSelection,
        Parameter(
            name="--pdf2docx", group=OPERATIONS, converter=_file_selection_converter
        ),
    ] = None,
    docx2pdf: Annotated[
        FileSelection,
        Parameter(
            name="--docx2pdf", group=OPERATIONS, converter=_file_selection_converter
        ),
    ] = None,
    compress_images: Annotated[
        FileSelection,
        Parameter(
            name="--compress-images",
            group=OPERATIONS,
            converter=_file_selection_converter,
        ),
    ] = None,
    delete: Annotated[bool, Parameter(name="--delete", group=OPERATIONS)] = False,
    workdir: Path | None = None,
    quality: Annotated[int | None, Parameter(validator=Number(gte=1, lte=100))] = None,
    delete_mode: DeleteMode = None,
    delete_pattern: str | None = None,
    delete_dir: Path | None = None,
    backup: bool = False,
) -> None:
    """Запускает TUI или одну пакетную операцию Office_Tweaks.

    Args:
        interactive: Запустить интерактивный Textual TUI.
        pdf2docx: Путь к PDF или all для всех PDF в --workdir.
        docx2pdf: Путь к DOCX или all для всех DOCX в --workdir.
        compress_images: Путь к изображению или all для всех изображений в --workdir.
        delete: Удалить файлы по заданному критерию без дополнительных вопросов.
        workdir: Рабочий каталог для пакетной операции all.
        quality: Целое качество сжатия изображений от 1 до 100.
        delete_mode: Критерий startswith, endswith, contains или extension.
        delete_pattern: Префикс, суффикс, подстрока или расширение для удаления.
        delete_dir: Каталог, в котором выполняется поиск и удаление.
        backup: Создать копии исходных файлов в backup/ перед обработкой.
    """
    started = perf_counter()
    auxiliary_used = _auxiliary_options_used(
        workdir, quality, delete_mode, delete_pattern, delete_dir, backup
    )
    no_operation = not any((interactive, pdf2docx, docx2pdf, compress_images, delete))
    if no_operation and not auxiliary_used:
        tui_main()
        return

    try:
        configure_logging()
        if interactive:
            if auxiliary_used:
                raise ValueError(
                    "Флаг --interactive нельзя сочетать с параметрами пакетной обработки"
                )
            tui_main()
            return
        if no_operation:
            raise ValueError("Вспомогательные параметры требуют выбора одной операции")
        if pdf2docx is not None:
            summary = _run_document_conversion(
                pdf2docx,
                workdir,
                frozenset({".pdf"}),
                convert_pdf_to_docx,
                "PDF → DOCX",
                backup,
                started,
            )
        elif docx2pdf is not None:
            summary = _run_document_conversion(
                docx2pdf,
                workdir,
                frozenset({".docx"}),
                convert_docx_to_pdf,
                "DOCX → PDF",
                backup,
                started,
            )
        elif compress_images is not None:
            summary = _run_compression(
                compress_images, workdir, quality, backup, started
            )
        else:
            summary = _run_delete(
                delete_mode, delete_pattern, delete_dir, backup, started
            )
    except EXPECTED_ERRORS as error:
        getLogger("office_tweaks.cli").error("CLI завершён с ошибкой: %s", error)
        error_console.print(f"[bold red]Ошибка:[/bold red] {error}")
        exit(1)

    _print_summary(summary)
    if summary.failed:
        exit(1)


def main() -> None:
    """Запускает Cyclopts и нормализует коды завершения к 0 или 1."""
    try:
        app()
    except SystemExit as error:
        if error.code == 2:
            exit(1)
        raise
