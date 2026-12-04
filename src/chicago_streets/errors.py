"""The package's one exception base class, so a caller catches one class whatever module raised."""


class ChicagoStreetsError(Exception):
    """Base class for every exception the package raises."""


class ConfigurationError(ChicagoStreetsError):
    """A setting the program needs is missing or invalid. Raised at start-up, before any work is done."""
