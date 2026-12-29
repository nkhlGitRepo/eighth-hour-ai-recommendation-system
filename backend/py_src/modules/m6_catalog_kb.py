"""
M6 — Catalog Knowledge Base

Responsibility: Be the single grounded source of truth for recommendations.
Structured attribute store: hard filters (category, fabric, size, colors,
silhouette, occasion) plus deterministic shape/category-affinity ranking.

Guardrails applied:
- InjectionDefense: parameterized queries only
- AuditLogger: log retrieval operations

Note: consent is verified upstream by M5 before a session reaches
retrieve() (session completion already guarantees consent), so this module
takes no ConsentTracker dependency of its own.
"""

from py_src.constants import SHAPE_CATEGORY_AFFINITY, MIN_RECOMMENDATIONS, FILTER_RELAXATION_ORDER
from py_src.guardrails.injection_defense import InjectionDefense
from py_src.guardrails.audit_logger import AuditLogger
from py_src.utils.logger import logger
from py_src.utils.errors import ModuleError


def shape_affinity_score(shape_class, item):
    """
    How well a catalog item suits a given body shape, as a single 0-1 score.

    1.0 if the item's flatters_shapes specifically includes this shape
    (an exact, keyword-derived match -- see CatalogKB._infer_flatters_shapes).
    Otherwise, the shared SHAPE_CATEGORY_AFFINITY score for the item's
    category (max 0.85), which always sorts below any specific match.

    Shared between M6 (ranking candidates) and M9 (scoring New Releases
    items) so the two can never disagree about how "well a shape suits a
    category" trades off against "this exact item is a known match".
    """
    if shape_class in item.get("flatters_shapes", []):
        return 1.0
    return SHAPE_CATEGORY_AFFINITY.get(shape_class, {}).get(item.get("category", ""), 0.5)


class CatalogKB:
    """Structured catalog knowledge base with attribute-based retrieval."""

    CATALOG_VERSION = "1.0.0"

    def __init__(self, products=None):
        self.items = {}  # sku -> CatalogItem
        self.catalog_version = self.CATALOG_VERSION
        self.last_synced = None

        # Indexes for fast filtering
        self.by_category = {}
        self.by_fabric = {}
        self.by_color = {}

        if products:
            self.rebuild(products)
        logger.info("M6 initialized", {"version": self.CATALOG_VERSION})

    def rebuild(self, products):
        """Rebuild the KB from fresh product data."""
        if not isinstance(products, list):
            raise ModuleError("Products must be a list", "M6")

        self.items.clear()
        self.by_category.clear()
        self.by_fabric.clear()
        self.by_color.clear()

        for product in products:
            try:
                item = self._normalize_product(product)
                sku = item["sku"]

                self.items[sku] = item

                # Index by category
                if item["category"] not in self.by_category:
                    self.by_category[item["category"]] = set()
                self.by_category[item["category"]].add(sku)

                # Index by fabric
                if item["fabric"] not in self.by_fabric:
                    self.by_fabric[item["fabric"]] = set()
                self.by_fabric[item["fabric"]].add(sku)

                # Index by colors
                for color in item["colors"]:
                    if color not in self.by_color:
                        self.by_color[color] = set()
                    self.by_color[color].add(sku)

            except Exception as err:
                logger.warn(
                    "Failed to normalize product",
                    {"product": product.get("slug"), "error": str(err)},
                )

        self.last_synced = 0  # Placeholder
        logger.info("M6 catalog rebuilt", {"item_count": len(self.items)})

    def _normalize_product(self, product):
        """Normalize a product to CatalogItem format."""
        return {
            "sku": product["slug"],
            "slug": product["slug"],
            "name": product["name"],
            "category": product["category"],
            "fabric": product["fabric"],
            "price": product["price"],
            "colors": product.get("colors", []),
            "sizes": product.get("sizes", []),
            "description": product.get("description", ""),
            "length": product.get("length", "Regular"),
            # Carried through for M7's length advice, which scales the published
            # length chart by (customer height / the height of the model this
            # piece was actually shot on). This normaliser builds an explicit
            # dict, so a field that isn't listed here is silently dropped -- and
            # these were, which made the per-product model height look wired up
            # while every garment quietly fell back to the default reference.
            # Four pieces are shot on a model 5cm taller than that default.
            "fit": product.get("fit"),
            "model_name": product.get("model_name"),
            "model_height_cm": product.get("model_height_cm"),
            "model_size": product.get("model_size"),
            "fit_flatterers": self._infer_fit_flatterers(product),
            "flatters_shapes": self._infer_flatters_shapes(product),
            # A product may carry several silhouettes (the brand tags the yoke
            # dress both "flowing" and "a_line"). silhouette_class keeps the
            # first for callers that read a single value.
            "silhouette_classes": self._silhouettes(product),
            "silhouette_class": self._silhouettes(product)[0],
            # The brand's own occasion tags when the product has them; the
            # category-based guess only for products that don't.
            "occasions": list(product.get("occasions") or []) or self._infer_occasions(product),
            "launched_at": product.get("launched_at"),
            # Real stock when the source knows it (Shopify variants do); the
            # local catalog file doesn't, so it keeps "everything in stock".
            "in_stock": product.get("in_stock", True),
            "sizes_in_stock": product.get("sizes_in_stock")
            or {size: True for size in product.get("sizes", [])},
            "catalog_version": self.CATALOG_VERSION,
            "last_synced": self.last_synced,
        }

    def _silhouettes(self, product):
        """Explicit silhouettes (a list, or the older single field), else the
        name-based guess -- always a non-empty list."""
        explicit = [s for s in (product.get("silhouettes") or []) if isinstance(s, str) and s]
        if explicit:
            return explicit
        return [product.get("silhouette") or self._infer_silhouette(product)]

    def _infer_silhouette(self, product):
        """Infer silhouette class from product name (fallback when the product
        has no explicit 'silhouette' field). Values match M4's VALID_SILHOUETTES."""
        name = product["name"].lower()
        if "vest" in name or "overlap" in name:
            return "fitted"
        if "wrap" in name:
            return "flowing"
        if "straight" in name:
            return "straight"
        if "pleated" in name or "a-line" in name:
            return "a_line"
        return "straight"

    def _infer_occasions(self, product):
        """
        Infer which occasions a product suits from its category.

        Deterministic, category-based heuristic (same style as
        _infer_silhouette/_infer_fit_flatterers above) since the catalog
        doesn't carry per-product occasion tags. Occasions with no
        corresponding product type (e.g. "gym") are intentionally left
        unmapped rather than forced onto formalwear.
        """
        category_occasions = {
            "Vests": ["work", "casual"],
            "Tops": ["work", "casual", "weekend"],
            "Skirts": ["work", "casual", "evening"],
            "Trousers": ["work", "casual"],
            "Dresses": ["evening", "date_night", "casual"],
            "Co-ord Sets": ["evening", "work", "date_night"],
        }
        return category_occasions.get(product["category"], [])

    # Which body shapes a name-keyword suggests a product flatters, grounded
    # in the same styling guidance M3's _generate_fit_notes already tells
    # customers (e.g. "wrap dresses are made for hourglass shapes"). Every
    # product also flatters "balanced" -- M3 tells balanced customers most
    # silhouettes work for them.
    KEYWORD_SHAPE_AFFINITY = {
        "wrap": ["pear", "hourglass", "apple"],
        "vest": ["pear", "hourglass", "apple", "athletic"],
        "pintuck": ["hourglass", "straight"],
        "wide-neck": ["athletic", "apple"],
        "boat-neck": ["athletic", "apple"],
        "pleated": ["pear", "athletic"],
        "a-line": ["pear", "athletic"],
        "straight": ["straight"],
    }

    def _infer_flatters_shapes(self, product):
        """
        Infer which body shape classes a product genuinely flatters, from
        the same name keywords used by _infer_fit_flatterers. Returns real
        BODY_SHAPE_CLASSES values (not free text) so callers can do an
        exact list-membership check instead of string-matching a
        human-readable description.
        """
        name = product["name"].lower()
        shapes = set()
        for keyword, matched_shapes in self.KEYWORD_SHAPE_AFFINITY.items():
            if keyword in name:
                shapes.update(matched_shapes)

        if not shapes:
            shapes.update(["straight", "balanced"])

        shapes.add("balanced")
        return sorted(shapes)

    def _infer_fit_flatterers(self, product):
        """Infer fit flatterers from product name."""
        hints = []
        name = product["name"].lower()

        if "straight" in name:
            hints.append("suits straight shapes")
        if "wrap" in name:
            hints.append("flatters pear and hourglass")
        if "vest" in name:
            hints.append("emphasizes waist")
        if "pintuck" in name:
            hints.append("adds structure")
        if "wide-neck" in name:
            hints.append("balances narrow shoulders")
        if "boat-neck" in name:
            hints.append("broadens shoulders")

        return "; ".join(hints) if hints else "versatile fit"

    @staticmethod
    def _stocked_in_her_size(item, safe_query):
        """
        Whether the item is in stock in the size she wears for ITS category.
        `size` is the fallback for a category the profile has no entry for;
        with no size known at all, nothing is excluded.
        """
        by_category = safe_query.get("sizes_by_category") or {}
        wanted = by_category.get(item.get("category"), safe_query.get("size"))
        if not wanted:
            return True
        return bool(item["sizes_in_stock"].get(wanted)) and item["in_stock"]

    def _apply_hard_filters(self, candidates, safe_query, active_filters):
        """
        Apply only the named hard filters, in a fixed order, to a candidate
        list. Used both for the normal (all-filters) pass and for each
        progressively-relaxed retry in retrieve() -- keeping this as its own
        method means "what does each filter actually check" has exactly one
        implementation, regardless of how many of them end up active.

        Args:
            candidates: List of CatalogItem dicts to filter
            safe_query: Sanitized query dict (from InjectionDefense)
            active_filters: Set/iterable of filter names (matching
                FILTER_RELAXATION_ORDER entries) currently in effect

        Returns:
            Filtered list of CatalogItem dicts
        """
        if "categories" in active_filters and safe_query.get("categories"):
            categories = safe_query["categories"]
            candidates = [item for item in candidates if item["category"] in categories]

        if "fabrics" in active_filters and safe_query.get("fabrics"):
            fabrics = safe_query["fabrics"]
            candidates = [item for item in candidates if item["fabric"] in fabrics]

        if "size" in active_filters and (
            safe_query.get("size") or safe_query.get("sizes_by_category")
        ):
            # Each item is checked against the size for ITS OWN category, not a
            # single size for the whole catalog. A customer who is M on top and
            # S below wears S skirts; filtering her skirts by M excluded the
            # ones she could actually buy and kept the ones she couldn't.
            # `size` remains the fallback for any category the profile has no
            # entry for, and for callers that only pass a single size.
            candidates = [item for item in candidates if self._stocked_in_her_size(item, safe_query)]

        if "preferred_colors" in active_filters and safe_query.get("preferred_colors"):
            preferred_colors = safe_query["preferred_colors"]
            candidates = [
                item for item in candidates
                # Ignore case: Shopify's colour option says "Forest green" where
                # the brand's colour list says "Forest Green".
                if any(c.casefold() in {p.casefold() for p in preferred_colors} for c in item["colors"])
            ]

        if "preferred_silhouettes" in active_filters and safe_query.get("preferred_silhouettes"):
            preferred_silhouettes = safe_query["preferred_silhouettes"]
            candidates = [
                item for item in candidates
                if any(s in preferred_silhouettes for s in item["silhouette_classes"])
            ]

        if "occasions" in active_filters and safe_query.get("occasions"):
            occasions = safe_query["occasions"]
            candidates = [
                item for item in candidates
                if any(o in occasions for o in item["occasions"])
            ]

        return candidates

    def retrieve(self, query_params, user_id=None, consent_tracker=None, min_results=MIN_RECOMMENDATIONS):
        """
        Main retrieval method with guardrails.

        Args:
            query_params: Dict with shape_class, categories, etc.
            user_id: Optional user ID for audit logging
            consent_tracker: Unused (kept for API compatibility)
            min_results: Guarantee at least this many results by
                progressively relaxing (dropping) hard filters -- softest
                preference signals first, see FILTER_RELAXATION_ORDER --
                when the full-strictness filter set returns fewer than this.
                Pass 0 to disable relaxation entirely and get the exact,
                unrelaxed filter result (including possibly empty).
                Never disclosed to the customer: a relaxed result looks
                exactly like any other recommendation in the response.

        Returns:
            List of CatalogItem dicts ranked by relevance
        """
        try:
            # Guardrail: Apply injection defense (sanitize parameters)
            safe_query = InjectionDefense.build_safe_retrieval_query(query_params)

            shape_class = safe_query.get("shape_class")
            categories = safe_query.get("categories", [])
            k = safe_query.get("k", 10)

            # Phase 1: Hard filters, relaxing one at a time (softest signal
            # first) until min_results is met or there's nothing left to drop.
            all_items = list(self.items.values())
            active_filters = list(FILTER_RELAXATION_ORDER)
            candidates = self._apply_hard_filters(all_items, safe_query, active_filters)

            relaxed = []
            # How many filters had been dropped when each piece first matched.
            dropped_for = {item["sku"]: 0 for item in candidates}
            target = min(min_results, k) if min_results else 0
            remaining_to_drop = list(FILTER_RELAXATION_ORDER)
            while len(candidates) < target and remaining_to_drop:
                dropped = remaining_to_drop.pop(0)
                active_filters.remove(dropped)
                relaxed.append(dropped)
                candidates = self._apply_hard_filters(all_items, safe_query, active_filters)
                for item in candidates:
                    dropped_for.setdefault(item["sku"], len(relaxed))

            if relaxed:
                logger.info(
                    "M6 relaxed filters to meet minimum recommendations",
                    {"dropped": relaxed, "candidates_after": len(candidates), "target": target},
                )

            # Phase 2: Shape-based ranking. A specific flatters_shapes match
            # always scores 1.0, strictly above any SHAPE_CATEGORY_AFFINITY
            # fallback (max 0.85), so a single score naturally produces the
            # same two-tier ordering without a separate tiebreak key -- see
            # shape_affinity_score() above.
            #
            # If filters had to be relaxed, pieces that matched before a filter
            # was dropped still come first: the only piece in her colour leads,
            # and since size is dropped last, pieces in her own size stay ahead
            # of those that aren't (M5 tells her which those are and what the
            # closest size is). The cut to k can't drop them either.
            results = sorted(
                candidates,
                key=lambda item: (
                    -dropped_for[item["sku"]],
                    shape_affinity_score(shape_class, item),
                ),
                reverse=True,
            )[:k]

            logger.debug(
                "M6 retrieval",
                {
                    "shape_class": shape_class,
                    "categories": len(categories),
                    "results": len(results),
                    "filters_relaxed": relaxed,
                },
            )

            # Audit: Log successful retrieval if user context provided
            if user_id:
                AuditLogger.log_event(
                    "RECOMMENDATION_RETRIEVED",
                    user_id,
                    {
                        "shape_class": shape_class,
                        "num_results": len(results),
                        "categories_requested": len(categories),
                        "filters_relaxed": relaxed,
                    }
                )

            return results

        except Exception as err:
            logger.error("M6 retrieval failed", err)
            raise

    def get_item(self, sku):
        """Get item by SKU (guarded)."""
        if not isinstance(sku, str) or len(sku) == 0:
            return None
        return self.items.get(sku)

    def validate_item_availability(self, sku, size, color):
        """Validate item availability (used by future fit-checker)."""
        item = self.items.get(sku)
        if not item:
            return {"valid": False, "reason": "SKU not found"}
        if not item["in_stock"]:
            return {"valid": False, "reason": "Out of stock"}
        if not item["sizes_in_stock"].get(size):
            return {"valid": False, "reason": f"Size {size} unavailable"}
        if color not in item["colors"]:
            return {"valid": False, "reason": f"Color {color} unavailable"}
        return {"valid": True}

    def stats(self):
        """Return catalog statistics."""
        return {
            "total_items": len(self.items),
            "categories": sorted(list(self.by_category.keys())),
            "fabrics": sorted(list(self.by_fabric.keys())),
            "colors": sorted(list(self.by_color.keys())),
            "catalog_version": self.CATALOG_VERSION,
            "last_synced": self.last_synced,
        }
