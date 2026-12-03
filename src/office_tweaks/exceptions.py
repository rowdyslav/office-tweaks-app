"""Исключения, отображаемые пользователю Office_Tweaks."""


class OfficeTweaksError(Exception):
    """Базовое исключение ожидаемых ошибок приложения."""


class DirectoryNotFoundError(OfficeTweaksError):
    """Указанный рабочий каталог недоступен или не существует."""


class ConversionError(OfficeTweaksError):
    """Документ не удалось преобразовать."""


class ImageCompressionError(OfficeTweaksError):
    """Изображение не удалось обработать или сохранить."""


class InvalidCriteriaError(OfficeTweaksError):
    """Критерий поиска файлов имеет неверный вид или значение."""
