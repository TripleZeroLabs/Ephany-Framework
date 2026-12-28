"""
Hooks for the generated OpenAPI schema.
"""

API_ALIAS_PREFIX = "/api/"


def exclude_api_alias(endpoints):
    """
    Describe each endpoint once.

    The API is served at the root and again under /api/ for clients that were
    configured before 0.4.0. Without this the schema would list everything
    twice.
    """
    return [
        endpoint for endpoint in endpoints
        if not endpoint[0].startswith(API_ALIAS_PREFIX)
    ]
