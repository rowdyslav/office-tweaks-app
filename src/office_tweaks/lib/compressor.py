"""Пакетное сжатие изображений с сохранением исходных файлов."""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageOps, ImageSequence

from .exceptions import ImageCompressionError
from .fs import validate_directory

type ProgressCallback = Callable[[int, int], None]

IMAGE_EXTENSIONS = frozenset({".jpg", ".jpeg", ".png", ".webp", ".gif"})


@dataclass(frozen=True, slots=True)
class CompressionReport:
    """Сводка исходного и итогового размера обработанных изображений."""

    processed: int
    original_bytes: int
    compressed_bytes: int

    @property
    def saved_bytes(self) -> int:
        """Возвращает разницу размеров в байтах."""
        return self.original_bytes - self.compressed_bytes

    @property
    def saved_megabytes(self) -> float:
        """Возвращает разницу размеров в мебибайтах."""
        return self.saved_bytes / (1024 * 1024)

    @property
    def saved_percent(self) -> float:
        """Возвращает процент изменения размера относительно оригиналов."""
        if self.original_bytes == 0:
            return 0.0
        return self.saved_bytes / self.original_bytes * 100


def _validate_options(quality: int, scale: float | None) -> None:
    if (
        isinstance(quality, bool)
        or not isinstance(quality, int)
        or not 1 <= quality <= 100
    ):
        raise ImageCompressionError("Качество должно быть целым числом от 1 до 100")
    if scale is not None and not 0 < scale <= 1:
        raise ImageCompressionError("Масштаб должен быть больше 0 и не больше 1")


def _validate_source(source: Path) -> Path:
    try:
        resolved = source.expanduser().resolve(strict=True)
    except OSError as error:
        raise ImageCompressionError(
            f"Изображение недоступно: {source}: {error}"
        ) from error
    if not resolved.is_file() or resolved.suffix.casefold() not in IMAGE_EXTENSIONS:
        raise ImageCompressionError(
            f"Ожидалось изображение JPEG, PNG, WEBP или GIF: {source}"
        )
    return resolved


def _resize_image(image: Image.Image, scale: float | None) -> Image.Image:
    """Уменьшает стороны изображения с качественной передискретизацией."""
    if scale is None or scale == 1:
        return image
    dimensions = (
        max(1, round(image.width * scale)),
        max(1, round(image.height * scale)),
    )
    return image.resize(dimensions, Image.Resampling.LANCZOS)


def _save_gif(opened: Image.Image, destination: Path, scale: float | None) -> None:
    """Сохраняет GIF, включая все кадры, задержки и цикл анимации."""
    frames: list[Image.Image] = []
    durations: list[int] = []
    disposals: list[int] = []
    for frame in ImageSequence.Iterator(opened):
        durations.append(frame.info.get("duration", opened.info.get("duration", 100)))
        disposals.append(getattr(frame, "disposal_method", 2))
        frames.append(_resize_image(frame.convert("RGBA"), scale))
    animated = len(frames) > 1 and any(
        frame.tobytes() != frames[0].tobytes() for frame in frames[1:]
    )
    frames[0].save(
        destination,
        format="GIF",
        save_all=animated,
        append_images=frames[1:] if animated else [],
        optimize=True,
        loop=opened.info.get("loop", 0),
        duration=durations if animated else durations[0],
        disposal=disposals if animated else disposals[0],
    )


def compress_image(source: Path, quality: int = 80, scale: float | None = None) -> Path:
    """Сохраняет оптимизированную копию изображения в подкаталог compressed."""
    _validate_options(quality, scale)
    resolved = _validate_source(source)
    destination_directory = resolved.parent / "compressed"
    destination = destination_directory / resolved.name
    image_format = {
        ".jpg": "JPEG",
        ".jpeg": "JPEG",
        ".png": "PNG",
        ".webp": "WEBP",
        ".gif": "GIF",
    }[resolved.suffix.casefold()]
    try:
        destination_directory.mkdir(exist_ok=True)
        with Image.open(resolved) as opened:
            if image_format == "GIF":
                _save_gif(opened, destination, scale)
            else:
                image = _resize_image(ImageOps.exif_transpose(opened), scale)
                options: dict[str, int | bool]
                if image_format == "JPEG":
                    if image.mode != "RGB":
                        image = image.convert("RGB")
                    options = {
                        "quality": quality,
                        "optimize": True,
                        "progressive": True,
                    }
                elif image_format == "PNG":
                    options = {"optimize": True, "compress_level": 9}
                else:
                    options = {"quality": quality, "method": 6}
                image.save(destination, format=image_format, **options)
    except Exception as error:
        raise ImageCompressionError(f"Не удалось сжать {resolved}: {error}") from error
    return destination


def _collect_sources(sources: Iterable[Path] | Path) -> tuple[Path, ...]:
    if isinstance(sources, Path):
        if sources.is_dir():
            directory = validate_directory(sources)
            return tuple(
                path
                for path in sorted(
                    directory.iterdir(), key=lambda item: item.name.casefold()
                )
                if path.is_file() and path.suffix.casefold() in IMAGE_EXTENSIONS
            )
        return (sources,)
    return tuple(dict.fromkeys(sources))


def compress_images(
    sources: Iterable[Path] | Path,
    quality: int = 80,
    scale: float | None = None,
    progress: ProgressCallback | None = None,
) -> CompressionReport:
    """Сжимает список файлов либо изображения верхнего уровня каталога."""
    _validate_options(quality, scale)
    paths = _collect_sources(sources)
    original_bytes = 0
    compressed_bytes = 0
    processed = 0
    for source in paths:
        resolved = _validate_source(source)
        try:
            original_bytes += resolved.stat().st_size
            destination = compress_image(resolved, quality, scale)
            compressed_bytes += destination.stat().st_size
        except ImageCompressionError:
            raise
        except OSError as error:
            raise ImageCompressionError(
                f"Не удалось получить размер {resolved}: {error}"
            ) from error
        processed += 1
        if progress is not None:
            progress(processed, len(paths))
    return CompressionReport(processed, original_bytes, compressed_bytes)
