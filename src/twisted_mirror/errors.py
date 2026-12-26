class TwistedMirrorError(Exception):
    """Base exception for user-facing Twisted Mirror failures."""


class InvalidPngError(TwistedMirrorError):
    pass


class IntegrityError(TwistedMirrorError):
    pass


class CapsuleNotFoundError(TwistedMirrorError):
    pass


class UnsupportedCapsuleError(TwistedMirrorError):
    pass


class PasswordRequiredError(TwistedMirrorError):
    pass


class DecryptionError(TwistedMirrorError):
    pass


class TargetValidationError(TwistedMirrorError):
    pass


class OutputExistsError(TwistedMirrorError):
    pass


class OperationCancelledError(TwistedMirrorError):
    """Raised when the user cancels a cooperative background operation."""
