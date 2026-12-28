"""Costs with a gap the shipped ones do not have.

SPDX-License-Identifier: AGPL-3.0-or-later
"""

from obliskiq.config import ObliskConfig


def without_tax_rate(settings: ObliskConfig, country: str) -> ObliskConfig:
    """The settings with the rate of ``country``'s transaction tax, and who owes it, not known."""
    taxes = [
        tax.model_copy(update={"rate": None, "effective_from": None, "sides": ["buy", "sell"]})
        if tax.issuer_country == country
        else tax
        for tax in settings.costs.taxes
    ]
    return settings.model_copy(update={"costs": settings.costs.model_copy(update={"taxes": taxes})})
