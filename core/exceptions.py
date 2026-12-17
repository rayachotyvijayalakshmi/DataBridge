"""Custom domain and validation exceptions for DataBridge."""


class DataBridgeError(Exception):
    """Base exception for all DataBridge domain errors."""


class FileValidationError(DataBridgeError):
    """Raised when an uploaded file fails type, size, or structural checks."""


class DuplicateDatasetError(DataBridgeError):
    """Raised when an upload matches an existing dataset without version confirmation."""


class DatabaseError(DataBridgeError):
    """Raised on database initialization or transactional persistence errors."""


class AuthorizationError(DataBridgeError):
    """Raised when a user lacks permission for a governance action."""


class ConfigurationError(DataBridgeError):
    """Raised when required environment configuration or credentials are missing."""


class ValidationError(DataBridgeError):
    """Raised when domain or governance input validation fails."""


class NotFoundError(DataBridgeError):
    """Raised when a requested database entity does not exist."""
