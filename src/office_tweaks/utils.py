"""Журнал, пользовательская конфигурация и резервные копии."""

from collections.abc import Callable, Iterable
from contextlib import suppress
from dataclasses import dataclass
from json import JSONDecodeError, dumps, load
from logging import INFO, FileHandler, Formatter, Logger, getLogger
from pathlib import Path
from shutil import copy2

from .exceptions import OfficeTweaksError
from .fs_manager import validate_directory

type ProgressCallback = Callable[[int, int], None]

CONFIG_PATH = Path("config.json")
LOG_PATH = Path("office_tweaks.log")
BACKUP_DIRECTORY = "backup"


@dataclass(frozen=True, slots=True)
class AppConfig:
    """Настройки, сохраняемые между запусками приложения."""

    last_directory: Path
    quality: int = 80
    backup_enabled: bool = False


def configure_logging() -> Logger:
    """Настраивает UTF-8 журнал приложения в текущем каталоге запуска."""
    logger = getLogger("office_tweaks")
    logger.setLevel(INFO)
    logger.propagate = False
    log_path = LOG_PATH.resolve()
    for handler in logger.handlers:
        if isinstance(handler, FileHandler) and Path(handler.baseFilename) == log_path:
            return logger
    handler = FileHandler(LOG_PATH, encoding="utf-8")
    handler.setFormatter(
        Formatter("%(asctime)s [%(levelname)s] %(message)s", "%Y-%m-%d %H:%M:%S")
    )
    logger.addHandler(handler)
    return logger


def load_config(path: Path = CONFIG_PATH) -> AppConfig:
    """Загружает настройки или возвращает безопасные значения по умолчанию."""
    logger = getLogger("office_tweaks.config")
    default = AppConfig(Path.cwd())
    try:
        with path.open(encoding="utf-8") as config_file:
            data = load(config_file)
    except FileNotFoundError:
        return default
    except (OSError, JSONDecodeError) as error:
        logger.error("Не удалось загрузить %s: %s", path, error)
        return default
    if not isinstance(data, dict):
        logger.error("Конфигурация %s должна содержать JSON-объект", path)
        return default

    directory_value = data.get("last_directory")
    quality_value = data.get("quality")
    backup_value = data.get("backup_enabled")
    directory = (
        Path(directory_value)
        if isinstance(directory_value, str)
        else default.last_directory
    )
    if not directory.is_dir():
        logger.warning("Сохранённый каталог недоступен: %s", directory)
        directory = default.last_directory
    quality = (
        quality_value
        if isinstance(quality_value, int)
        and not isinstance(quality_value, bool)
        and 1 <= quality_value <= 100
        else default.quality
    )
    backup_enabled = (
        backup_value if isinstance(backup_value, bool) else default.backup_enabled
    )
    return AppConfig(directory, quality, backup_enabled)


def save_config(config: AppConfig, path: Path = CONFIG_PATH) -> None:
    """Сохраняет настройки в JSON с заменой предыдущего файла."""
    logger = getLogger("office_tweaks.config")
    temporary = path.with_suffix(f"{path.suffix}.tmp")
    content = {
        "last_directory": str(config.last_directory),
        "quality": config.quality,
        "backup_enabled": config.backup_enabled,
    }
    try:
        temporary.write_text(
            dumps(content, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        temporary.replace(path)
    except (OSError, TypeError) as error:
        with suppress(OSError):
            temporary.unlink(missing_ok=True)
        logger.error("Не удалось сохранить %s: %s", path, error)
        raise OfficeTweaksError(f"Не удалось сохранить {path}: {error}") from error
    logger.info("Конфигурация сохранена: %s", path)


def create_backups(sources: Iterable[Path]) -> tuple[Path, ...]:
    """Копирует исходные файлы в их подкаталоги backup с сохранением метаданных."""
    logger = getLogger("office_tweaks.backup")
    backups: list[Path] = []
    for source in dict.fromkeys(sources):
        try:
            resolved = source.expanduser().resolve(strict=True)
            if not resolved.is_file():
                raise OfficeTweaksError(
                    f"Резервируемый путь не является файлом: {source}"
                )
            backup_directory = resolved.parent / BACKUP_DIRECTORY
            backup_directory.mkdir(exist_ok=True)
            destination = backup_directory / resolved.name
            copy2(resolved, destination)
        except OfficeTweaksError:
            raise
        except (OSError, RuntimeError) as error:
            logger.error("Ошибка резервного копирования %s: %s", source, error)
            raise OfficeTweaksError(
                f"Не удалось создать резервную копию {source}: {error}"
            ) from error
        backups.append(destination)
        logger.info("Создана резервная копия: %s -> %s", resolved, destination)
    return tuple(backups)


def list_backups(directory: Path) -> tuple[Path, ...]:
    """Возвращает обычные файлы верхнего уровня каталога backup."""
    resolved = validate_directory(directory)
    backup_directory = resolved / BACKUP_DIRECTORY
    if not backup_directory.exists():
        return ()
    if not backup_directory.is_dir():
        raise OfficeTweaksError(
            f"Путь backup не является каталогом: {backup_directory}"
        )
    try:
        return tuple(
            sorted(
                (
                    path
                    for path in backup_directory.iterdir()
                    if path.is_file() and not path.is_symlink()
                ),
                key=lambda path: path.name.casefold(),
            )
        )
    except OSError as error:
        raise OfficeTweaksError(
            f"Не удалось прочитать резервные копии {backup_directory}: {error}"
        ) from error


def restore_backups(
    directory: Path, progress: ProgressCallback | None = None
) -> tuple[Path, ...]:
    """Восстанавливает файлы из backup и сохраняет сами резервные копии."""
    logger = getLogger("office_tweaks.backup")
    resolved = validate_directory(directory)
    backups = list_backups(resolved)
    restored: list[Path] = []
    for backup in backups:
        destination = resolved / backup.name
        try:
            copy2(backup, destination)
        except OSError as error:
            logger.error("Ошибка восстановления %s: %s", backup, error)
            raise OfficeTweaksError(
                f"Не удалось восстановить {backup}: {error}"
            ) from error
        restored.append(destination)
        logger.info("Восстановлен файл: %s -> %s", backup, destination)
        if progress is not None:
            progress(len(restored), len(backups))
    return tuple(restored)
