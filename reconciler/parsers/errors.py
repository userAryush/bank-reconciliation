"""Parser-specific exceptions."""


class UnsupportedLayoutError(Exception):
    """Raised when a PDF does not contain a supported statement layout."""


class LLMError(Exception):
    """Raised when an LLM client cannot complete a request."""
