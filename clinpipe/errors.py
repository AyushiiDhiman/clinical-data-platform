class PipelineInputError(Exception):
    """The input folder does not have the expected layout (clear, user-facing)."""


class PrivacyAuditError(Exception):
    """The privacy audit found identifying detail in an output; output removed."""


class QueryError(ValueError):
    """The query is malformed or asks for something the API does not allow."""
