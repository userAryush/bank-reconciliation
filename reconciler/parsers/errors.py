"""Parser-specific exceptions."""


class UnsupportedLayoutError(Exception):
    """Raised when a PDF does not contain a supported statement layout."""
