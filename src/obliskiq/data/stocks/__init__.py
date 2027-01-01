"""The stock collector (``stocks``): the SEC's listings, its XBRL frames and Yahoo's daily bars,
collected forward and kept for the thesis book's stock screen (MASTER_PLAN §5.5; DECISIONS D180).
Each part is its own source with its own run record and health: ``stock_listings``,
``stock_fundamentals`` and ``stock_bars``; and, for shares abroad and identifiers,
``stocks_abroad`` and ``stock_isins``.

SPDX-License-Identifier: AGPL-3.0-or-later
"""
