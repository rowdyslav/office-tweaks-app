"""Интерактивный Textual-интерфейс Office_Tweaks."""

from collections.abc import Callable
from importlib.resources import files
from logging import getLogger
from pathlib import Path
from typing import ClassVar

from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import (
    Button,
    Checkbox,
    DataTable,
    Footer,
    Header,
    Input,
    Label,
    ProgressBar,
    Select,
    Static,
    TabbedContent,
    TabPane,
)

from .lib.compressor import IMAGE_EXTENSIONS, CompressionReport, compress_images
from .lib.converters import convert_docx_to_pdfs, convert_pdfs_to_docx
from .lib.exceptions import OfficeTweaksError
from .lib.fs import (
    DeletionPreview,
    FileCriterion,
    FileInfo,
    delete_files,
    find_files,
    list_files,
    validate_directory,
)
from .lib.utils import (
    AppConfig,
    configure_logging,
    create_backups,
    list_backups,
    load_config,
    restore_backups,
    save_config,
)

type ProgressCallback = Callable[[int, int], None]
type BackgroundOperation = Callable[[ProgressCallback], str]


class DeleteConfirmationScreen(ModalScreen[bool]):
    """Модальное подтверждение удаления конкретного предпросмотра."""

    BINDINGS: ClassVar[list[BindingType]] = [Binding("escape", "cancel", "Отмена")]

    def __init__(self, preview: DeletionPreview) -> None:
        super().__init__()
        self.preview = preview

    def compose(self) -> ComposeResult:
        """Создаёт список удаляемых файлов и кнопки решения."""
        names = "\n".join(info.path.name for info in self.preview.files)
        with Vertical(id="delete-dialog"):
            yield Label("Подтверждение удаления", id="delete-title")
            yield Static(
                f"Файлов: {len(self.preview.files)}\n"
                f"Общий размер: {OfficeTweaksApp.format_size(self.preview.total_size)}\n"
                "Операцию нельзя отменить после подтверждения."
            )
            yield VerticalScroll(Static(names), id="delete-files")
            with Horizontal(classes="dialog-buttons"):
                yield Button("Удалить", variant="error", id="confirm-delete")
                yield Button("Отмена", variant="primary", id="cancel-delete")

    @on(Button.Pressed, "#confirm-delete")
    def _confirm(self) -> None:
        self.dismiss(True)

    @on(Button.Pressed, "#cancel-delete")
    def _cancel(self) -> None:
        self.dismiss(False)

    def action_cancel(self) -> None:
        """Закрывает окно без удаления файлов."""
        self.dismiss(False)


class RestoreConfirmationScreen(ModalScreen[bool]):
    """Подтверждает восстановление и замену одноимённых файлов."""

    BINDINGS: ClassVar[list[BindingType]] = [Binding("escape", "cancel", "Отмена")]

    def __init__(self, backups: tuple[Path, ...]) -> None:
        super().__init__()
        self.backups = backups

    def compose(self) -> ComposeResult:
        """Показывает файлы, которые будут восстановлены из backup."""
        names = "\n".join(path.name for path in self.backups)
        with Vertical(id="restore-dialog"):
            yield Label("Восстановление из backup/", id="restore-title")
            yield Static(
                f"Файлов: {len(self.backups)}\n"
                "Одноимённые файлы в рабочем каталоге будут заменены."
            )
            yield VerticalScroll(Static(names), id="restore-files")
            with Horizontal(classes="dialog-buttons"):
                yield Button("Восстановить", variant="warning", id="confirm-restore")
                yield Button("Отмена", variant="primary", id="cancel-restore")

    @on(Button.Pressed, "#confirm-restore")
    def _confirm(self) -> None:
        """Подтверждает восстановление выбранного набора копий."""
        self.dismiss(True)

    @on(Button.Pressed, "#cancel-restore")
    def _cancel(self) -> None:
        """Закрывает окно без восстановления."""
        self.dismiss(False)

    def action_cancel(self) -> None:
        """Отменяет восстановление клавишей Escape."""
        self.dismiss(False)


class OfficeTweaksApp(App[None]):
    """TUI-приложение для документов, изображений и файловых операций."""

    CSS = files("office_tweaks").joinpath("styles.tcss").read_text(encoding="utf-8")
    TITLE = "Office_Tweaks"
    SUB_TITLE = "Файловые операции"
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("ctrl+q", "quit", "Выход"),
        Binding("f5", "refresh", "Обновить"),
    ]

    def __init__(self) -> None:
        super().__init__()
        self._config = load_config()
        self._operation_logger = getLogger("office_tweaks.tui")
        self.current_directory = self._config.last_directory
        self._quality = self._config.quality
        self._backup_enabled = self._config.backup_enabled
        self._files: tuple[FileInfo, ...] = ()
        self._selected: set[Path] = set()
        self._busy = False

    def compose(self) -> ComposeResult:
        """Создаёт панели навигации, таблицу и вкладки операций."""
        yield Header()
        with Vertical(id="body"):
            with Horizontal(id="directory-bar"):
                yield Label("Каталог", classes="field-label")
                yield Input(str(self.current_directory), id="directory-input")
                yield Button(
                    "Открыть",
                    id="change-directory",
                    classes="operation",
                    variant="primary",
                )
            yield Static(str(self.current_directory), id="current-directory")
            yield DataTable(id="file-table")
            with TabbedContent(id="operations"):
                with TabPane("Навигация", id="navigation"):
                    yield Static(
                        "Enter или клик по строке переключает выделение. "
                        "Без выделения операции применяются ко всем подходящим файлам."
                    )
                    with Horizontal(classes="operation-row"):
                        yield Button(
                            "Обновить (F5)", id="refresh-files", classes="operation"
                        )
                        yield Button(
                            "Выбрать все", id="select-all", classes="operation"
                        )
                        yield Button(
                            "Снять выделение", id="clear-selection", classes="operation"
                        )
                    with Horizontal(classes="settings-row"):
                        yield Checkbox(
                            "Создавать резервные копии в backup/",
                            value=self._backup_enabled,
                            id="backup-enabled",
                        )
                        yield Button(
                            "Восстановить из backup/",
                            id="restore-backups",
                            classes="operation",
                            variant="warning",
                        )
                with TabPane("PDF ↔ DOCX", id="documents"):
                    yield Static(
                        "Результаты сохраняются рядом с исходными документами."
                    )
                    with Horizontal(classes="operation-row"):
                        yield Button(
                            "PDF → DOCX",
                            id="pdf-to-docx",
                            classes="operation",
                            variant="primary",
                        )
                        yield Button(
                            "DOCX → PDF",
                            id="docx-to-pdf",
                            classes="operation",
                            variant="primary",
                        )
                with TabPane("Сжатие фото", id="images"):
                    yield Static(
                        "Копии сохраняются в compressed/. Масштаб 0.5 уменьшит стороны вдвое."
                    )
                    with Horizontal(classes="settings-row"):
                        yield Label("Качество 1–100", classes="field-label")
                        yield Input(
                            str(self._quality), id="quality-input", type="integer"
                        )
                        yield Label("Масштаб", classes="field-label")
                        yield Input(
                            "1.0", id="scale-input", placeholder="Например, 0.5"
                        )
                    yield Button(
                        "Сжать изображения",
                        id="compress-images",
                        classes="operation",
                        variant="primary",
                    )
                with TabPane("Удаление по критериям", id="deletion"):
                    yield Static(
                        "Поиск выполняется без рекурсии. Сначала показывается предпросмотр."
                    )
                    with Horizontal(classes="settings-row"):
                        yield Select(
                            [
                                ("По расширению", FileCriterion.EXTENSION),
                                ("По началу имени", FileCriterion.PREFIX),
                                ("По концу имени", FileCriterion.SUFFIX),
                                ("По подстроке", FileCriterion.CONTAINS),
                            ],
                            value=FileCriterion.EXTENSION,
                            allow_blank=False,
                            id="criterion-select",
                        )
                        yield Input("pdf", id="criterion-input")
                    yield Button(
                        "Предпросмотр удаления",
                        id="preview-deletion",
                        classes="operation",
                        variant="error",
                    )
            with Horizontal(id="progress-row"):
                yield ProgressBar(total=100, show_eta=False, id="operation-progress")
                yield Static("Готово", id="status")
        yield Footer()

    def on_mount(self) -> None:
        """Настраивает таблицу и загружает текущий каталог."""
        table = self.query_one("#file-table", DataTable)
        table.cursor_type = "row"
        table.zebra_stripes = True
        table.add_column("", key="selected", width=3)
        table.add_column("Имя", key="name")
        table.add_column("Размер", key="size")
        table.add_column("Изменён", key="modified")
        self._refresh_files()

    def save_configuration(self, notify: bool = True) -> None:
        """Сохраняет каталог, качество и настройку резервного копирования."""
        self._config = AppConfig(
            self.current_directory, self._quality, self._backup_enabled
        )
        try:
            save_config(self._config)
        except OfficeTweaksError as error:
            if notify:
                self._report_error(str(error))

    def _persist_configuration(self) -> None:
        """Сохраняет изменённые настройки и показывает ошибку записи."""
        self.save_configuration()

    @on(Checkbox.Changed, "#backup-enabled")
    def _backup_changed(self, event: Checkbox.Changed) -> None:
        """Применяет и сохраняет режим резервного копирования."""
        self._backup_enabled = event.value
        self._persist_configuration()

    @on(Input.Changed, "#quality-input")
    def _quality_changed(self, event: Input.Changed) -> None:
        """Сохраняет каждое новое корректное значение качества."""
        try:
            quality = int(event.value)
        except ValueError:
            return
        if 1 <= quality <= 100:
            self._quality = quality
            self._persist_configuration()

    def _report_error(self, message: str) -> None:
        """Записывает синхронную ошибку в журнал и уведомление."""
        self._operation_logger.error(message)
        self.notify(message, severity="error")

    @staticmethod
    def format_size(size: int) -> str:
        """Форматирует байты в компактную запись с двоичными единицами."""
        value = float(size)
        for unit in ("Б", "КиБ", "МиБ", "ГиБ"):
            if abs(value) < 1024 or unit == "ГиБ":
                return f"{value:.1f} {unit}" if unit != "Б" else f"{size} Б"
            value /= 1024
        return f"{value:.1f} ГиБ"

    def _refresh_files(self) -> None:
        try:
            self._files = list_files(self.current_directory)
        except OfficeTweaksError as error:
            self._report_error(str(error))
            return
        existing = {info.path for info in self._files}
        self._selected.intersection_update(existing)
        table = self.query_one("#file-table", DataTable)
        table.clear()
        for info in self._files:
            marker = "✓" if info.path in self._selected else ""
            table.add_row(
                marker,
                info.path.name,
                self.format_size(info.size),
                info.modified.strftime("%Y-%m-%d %H:%M"),
                key=str(info.path),
            )
        self.query_one("#current-directory", Static).update(str(self.current_directory))
        self._update_status()

    def _update_status(self, message: str | None = None) -> None:
        status = (
            message or f"Файлов: {len(self._files)} | Выбрано: {len(self._selected)}"
        )
        self.query_one("#status", Static).update(status)

    @on(DataTable.RowSelected, "#file-table")
    def _toggle_row(self, event: DataTable.RowSelected) -> None:
        path = Path(str(event.row_key.value))
        if path in self._selected:
            self._selected.remove(path)
            marker = ""
        else:
            self._selected.add(path)
            marker = "✓"
        event.control.update_cell(event.row_key, "selected", marker)
        self._update_status()

    def _change_directory(self) -> None:
        directory = Path(self.query_one("#directory-input", Input).value)
        try:
            self.current_directory = validate_directory(directory)
        except OfficeTweaksError as error:
            self._report_error(str(error))
            return
        self._selected.clear()
        self.query_one("#directory-input", Input).value = str(self.current_directory)
        self._refresh_files()
        self._persist_configuration()

    @on(Input.Submitted, "#directory-input")
    def _directory_submitted(self) -> None:
        self._change_directory()

    @on(Button.Pressed)
    def _button_pressed(self, event: Button.Pressed) -> None:
        match event.button.id:
            case "change-directory":
                self._change_directory()
            case "refresh-files":
                self._refresh_files()
            case "select-all":
                self._selected = {info.path for info in self._files}
                self._refresh_files()
            case "clear-selection":
                self._selected.clear()
                self._refresh_files()
            case "pdf-to-docx":
                self._start_pdf_conversion()
            case "docx-to-pdf":
                self._start_docx_conversion()
            case "compress-images":
                self._start_compression()
            case "preview-deletion":
                self._preview_deletion()
            case "restore-backups":
                self._preview_restore()

    def action_refresh(self) -> None:
        """Перечитывает содержимое рабочего каталога."""
        if not self._busy:
            self._refresh_files()

    def _paths_for_operation(self, extensions: frozenset[str]) -> tuple[Path, ...]:
        source = self._selected or {info.path for info in self._files}
        return tuple(
            info.path
            for info in self._files
            if info.path in source and info.path.suffix.casefold() in extensions
        )

    def _no_files(self, description: str) -> None:
        self.notify(f"Нет файлов для операции: {description}", severity="warning")

    def _start_pdf_conversion(self) -> None:
        paths = self._paths_for_operation(frozenset({".pdf"}))
        if not paths:
            self._no_files("PDF")
            return
        self._start_operation(
            lambda progress: self._pdf_task(paths, progress, self._backup_enabled)
        )

    def _pdf_task(
        self, paths: tuple[Path, ...], progress: ProgressCallback, backup: bool
    ) -> str:
        backups = create_backups(paths) if backup else ()
        outputs = convert_pdfs_to_docx(paths, progress=progress)
        return f"Создано DOCX: {len(outputs)} | Резервных копий: {len(backups)}"

    def _start_docx_conversion(self) -> None:
        paths = self._paths_for_operation(frozenset({".docx"}))
        if not paths:
            self._no_files("DOCX")
            return
        self._start_operation(
            lambda progress: self._docx_task(paths, progress, self._backup_enabled)
        )

    def _docx_task(
        self, paths: tuple[Path, ...], progress: ProgressCallback, backup: bool
    ) -> str:
        backups = create_backups(paths) if backup else ()
        outputs = convert_docx_to_pdfs(paths, progress=progress)
        return f"Создано PDF: {len(outputs)} | Резервных копий: {len(backups)}"

    def _start_compression(self) -> None:
        paths = self._paths_for_operation(IMAGE_EXTENSIONS)
        if not paths:
            self._no_files("JPEG, PNG, WEBP, GIF")
            return
        try:
            quality = int(self.query_one("#quality-input", Input).value)
            scale_text = self.query_one("#scale-input", Input).value.strip()
            scale = float(scale_text) if scale_text else None
            if not 1 <= quality <= 100 or scale is not None and not 0 < scale <= 1:
                raise ValueError
        except ValueError:
            self._report_error(
                "Качество должно быть 1–100, масштаб — от 0 до 1 или пустым"
            )
            return
        self._quality = quality
        self._start_operation(
            lambda progress: self._compression_task(
                paths, quality, scale, progress, self._backup_enabled
            )
        )

    def _compression_task(
        self,
        paths: tuple[Path, ...],
        quality: int,
        scale: float | None,
        progress: ProgressCallback,
        backup: bool,
    ) -> str:
        backups = create_backups(paths) if backup else ()
        report = compress_images(paths, quality, scale, progress)
        return f"{self._compression_message(report)} | Резервных копий: {len(backups)}"

    @staticmethod
    def _compression_message(report: CompressionReport) -> str:
        return (
            f"Обработано: {report.processed} | Экономия: "
            f"{report.saved_megabytes:.2f} МиБ ({report.saved_percent:.1f}%)"
        )

    def _preview_deletion(self) -> None:
        criterion = self.query_one("#criterion-select", Select).value
        value = self.query_one("#criterion-input", Input).value
        try:
            preview = find_files(self.current_directory, str(criterion), value)
        except OfficeTweaksError as error:
            self._report_error(str(error))
            return
        if not preview.files:
            self.notify("По критерию ничего не найдено", severity="warning")
            return
        self.push_screen(
            DeleteConfirmationScreen(preview),
            callback=lambda confirmed: self._deletion_confirmed(confirmed, preview),
        )

    def _deletion_confirmed(
        self, confirmed: bool | None, preview: DeletionPreview
    ) -> None:
        if confirmed:
            self._start_operation(
                lambda progress: self._deletion_task(preview, progress)
            )
        else:
            self._update_status("Удаление отменено")

    def _deletion_task(
        self, preview: DeletionPreview, progress: ProgressCallback
    ) -> str:
        deleted_count = 0
        failed_count = 0
        messages: list[str] = []
        total = len(preview.files)
        for index, info in enumerate(preview.files, start=1):
            single_preview = DeletionPreview(preview.directory, (info,), info.size)
            try:
                deleted = delete_files(single_preview)
            except OfficeTweaksError as error:
                failed_count += 1
                message = f"Ошибка: {info.path.name}: {error}"
                self._operation_logger.error(message)
                messages.append(message)
            else:
                for result in deleted:
                    deleted_count += 1
                    self._operation_logger.info(result.status)
                    messages.append(
                        f"Удалён: {result.path.name} ({self.format_size(result.size)})"
                    )
            finally:
                progress(index, total)
        summary = f"Удалено файлов: {deleted_count} | Ошибок: {failed_count}"
        return "\n".join((summary, *messages))

    def _preview_restore(self) -> None:
        """Показывает набор резервных копий перед восстановлением."""
        try:
            backups = list_backups(self.current_directory)
        except OfficeTweaksError as error:
            self._report_error(str(error))
            return
        if not backups:
            self.notify("В каталоге backup/ нет файлов", severity="warning")
            return
        self.push_screen(
            RestoreConfirmationScreen(backups), callback=self._restore_confirmed
        )

    def _restore_confirmed(self, confirmed: bool | None) -> None:
        """Запускает восстановление только после подтверждения."""
        if confirmed:
            self._start_operation(self._restore_task)
        else:
            self._update_status("Восстановление отменено")

    def _restore_task(self, progress: ProgressCallback) -> str:
        """Восстанавливает копии текущего каталога в фоновом worker."""
        restored = restore_backups(self.current_directory, progress)
        return f"Восстановлено файлов: {len(restored)}"

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        for button in self.query(Button):
            if "operation" in button.classes:
                button.disabled = busy

    def _start_operation(self, operation: BackgroundOperation) -> None:
        if self._busy:
            self.notify("Дождитесь завершения текущей операции", severity="warning")
            return
        self._set_busy(True)
        self.query_one("#operation-progress", ProgressBar).update(progress=0)
        self._update_status("Выполняется операция…")
        self._run_operation(operation)

    def _thread_progress(self, current: int, total: int) -> None:
        self.call_from_thread(self._set_progress, current, total)

    def _set_progress(self, current: int, total: int) -> None:
        percent = current / total * 100 if total else 0
        self.query_one("#operation-progress", ProgressBar).update(progress=percent)
        self._update_status(f"Выполнено: {current}/{total}")

    @work(thread=True, group="file-operation", exclusive=True, exit_on_error=False)
    def _run_operation(self, operation: BackgroundOperation) -> None:
        try:
            message = operation(self._thread_progress)
        except OfficeTweaksError as error:
            self._operation_logger.error("Операция завершилась ошибкой: %s", error)
            self.call_from_thread(self._operation_failed, str(error))
        except Exception as error:
            self._operation_logger.exception("Непредвиденная ошибка операции")
            self.call_from_thread(
                self._operation_failed,
                f"Непредвиденная ошибка: {type(error).__name__}: {error}",
            )
        else:
            self.call_from_thread(self._operation_succeeded, message)

    def _operation_succeeded(self, message: str) -> None:
        self._operation_logger.info("Операция выполнена: %s", message)
        self._set_busy(False)
        self._selected.clear()
        self._refresh_files()
        self._update_status(message)
        self.notify(message, title="Операция завершена")

    def _operation_failed(self, message: str) -> None:
        self._set_busy(False)
        self.query_one("#operation-progress", ProgressBar).update(progress=0)
        self._update_status("Операция завершилась с ошибкой")
        self.notify(message, title="Ошибка", severity="error", timeout=8)


def main() -> None:
    """Запускает приложение Office_Tweaks."""
    logger = configure_logging()
    logger.info("Запуск приложения Office_Tweaks")
    app = OfficeTweaksApp()
    try:
        app.run()
    except Exception:
        logger.exception("Критическая ошибка приложения")
        raise
    finally:
        app.save_configuration(notify=False)
        logger.info("Завершение приложения Office_Tweaks")
