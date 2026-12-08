"""OmniBot adapter services: contract translation over Dograh.

This package holds the reusable adapter logic for the frozen dashboard
contract (docs/execution/08-api-contracts.md). Route handlers stay
HTTP-only and call into here and into api/services/omnibot/dograh_client.py.
No provider key, token, password or secret appears in this package.
"""

from api.services.omnibot.errors import OmnibotError, contract_error

__all__ = ["OmnibotError", "contract_error"]
