"""Integration tests for M3 + M6 workflow."""

import pytest
from py_src.modules.m3_body_shape_profiler import BodyShapeProfiler
from py_src.modules.m6_catalog_kb import CatalogKB
from py_src.constants import MIN_RECOMMENDATIONS
from tests.fixtures import MEASUREMENTS, PRODUCTS


class TestIntegration:
    """Integration tests for complete styling workflow."""

    def setup_method(self):
        """Set up test fixtures."""
        self.profiler = BodyShapeProfiler()
        self.catalog = CatalogKB(PRODUCTS)

    def test_workflow_pear_shape_retrieve_recommendations(self):
        """PEAR shape should retrieve relevant recommendations."""
        profile = self.profiler.profile(MEASUREMENTS["pear"])
        shape_class = profile["shape_class"]
        results = self.catalog.retrieve({"shape_class": shape_class, "categories": ["Tops", "Skirts"]})
        assert len(results) > 0
        assert profile["shape_class"] == "pear"

    def test_workflow_hourglass_shape_retrieve_recommendations(self):
        """HOURGLASS shape should retrieve relevant recommendations."""
        profile = self.profiler.profile(MEASUREMENTS["hourglass"])
        shape_class = profile["shape_class"]
        results = self.catalog.retrieve({"shape_class": shape_class, "categories": ["Dresses"]})
        assert len(results) > 0
        assert profile["shape_class"] == "hourglass"

    def test_workflow_apple_shape_retrieve_recommendations(self):
        """APPLE shape should retrieve relevant recommendations."""
        profile = self.profiler.profile(MEASUREMENTS["apple"])
        shape_class = profile["shape_class"]
        results = self.catalog.retrieve({"shape_class": shape_class})
        assert len(results) > 0
        assert profile["shape_class"] == "apple"

    def test_workflow_athletic_shape_retrieve_recommendations(self):
        """ATHLETIC shape should retrieve relevant recommendations."""
        profile = self.profiler.profile(MEASUREMENTS["athletic"])
        shape_class = profile["shape_class"]
        results = self.catalog.retrieve({"shape_class": shape_class})
        assert len(results) > 0
        assert profile["shape_class"] == "athletic"

    def test_workflow_straight_shape_retrieve_recommendations(self):
        """STRAIGHT shape should retrieve relevant recommendations."""
        profile = self.profiler.profile(MEASUREMENTS["straight"])
        shape_class = profile["shape_class"]
        results = self.catalog.retrieve({"shape_class": shape_class})
        assert len(results) > 0
        assert profile["shape_class"] == "straight"

    def test_workflow_balanced_shape_retrieve_recommendations(self):
        """BALANCED shape should retrieve relevant recommendations."""
        profile = self.profiler.profile(MEASUREMENTS["balanced"])
        shape_class = profile["shape_class"]
        results = self.catalog.retrieve({"shape_class": shape_class})
        assert len(results) > 0
        assert profile["shape_class"] == "balanced"

    def test_workflow_build_complete_outfit(self):
        """Should build outfit across multiple categories."""
        profile = self.profiler.profile(MEASUREMENTS["pear"])
        tops = self.catalog.retrieve({"shape_class": profile["shape_class"], "categories": ["Tops"], "k": 2})
        skirts = self.catalog.retrieve({"shape_class": profile["shape_class"], "categories": ["Skirts"], "k": 2})
        assert len(tops) > 0
        assert len(skirts) > 0

    def test_workflow_integrate_color_preferences(self):
        """Should integrate color preferences."""
        profile = self.profiler.profile(MEASUREMENTS["pear"])
        results = self.catalog.retrieve({"shape_class": profile["shape_class"], "preferred_colors": ["Black", "Navy"], "k": 5})
        for result in results:
            assert any(color in result["colors"] for color in ["Black", "Navy"])

    def test_workflow_integrate_fabric_preferences(self):
        """Should integrate fabric preferences."""
        profile = self.profiler.profile(MEASUREMENTS["pear"])
        results = self.catalog.retrieve({"shape_class": profile["shape_class"], "fabrics": ["Cotton"], "k": 5}, min_results=0)
        assert results
        for result in results:
            assert result["fabric"] == "Cotton"

    @pytest.mark.parametrize("shape", sorted(k for k in MEASUREMENTS if not k.startswith("invalid")))
    def test_workflow_validate_size_availability(self, shape):
        """
        Should check size availability before recommending.

        Checked for every fixture body rather than one, and against whichever
        size the chart gives it: the pear used to be an XS top and became XXS
        when the size guide was revised, and this test silently depended on
        that size being one the fixture catalog stocks. When nothing stocks her
        size, M6 relaxes the size filter by design (a last resort), so the
        strict filter is checked directly and the relaxed path only when it
        can't apply.
        """
        profile = self.profiler.profile(MEASUREMENTS[shape])
        top_size = profile["size_recommendation_by_category"]["tops"]
        query = {"shape_class": profile["shape_class"], "size": top_size}
        stocked = [p for p in PRODUCTS if top_size in p["sizes"]]

        strict = self.catalog.retrieve(query, min_results=0)
        assert all(top_size in r["sizes_in_stock"] for r in strict)
        assert len(strict) == min(len(stocked), 10), "strict filter dropped stocked products"

        if len(stocked) >= MIN_RECOMMENDATIONS:
            for result in self.catalog.retrieve(query):
                assert top_size in result["sizes_in_stock"]

    def test_workflow_recommendations_have_complete_data(self):
        """Recommendations should have all required fields."""
        profile = self.profiler.profile(MEASUREMENTS["pear"])
        results = self.catalog.retrieve({"shape_class": profile["shape_class"]})
        required_fields = ["sku", "name", "category", "price", "colors", "sizes"]
        for result in results:
            for field in required_fields:
                assert field in result, f"Missing field: {field}"

    def test_workflow_handles_invalid_measurements_gracefully(self):
        """Invalid measurements should raise error gracefully."""
        from py_src.utils.errors import ModuleError
        with pytest.raises(ModuleError):
            self.profiler.profile(MEASUREMENTS["invalid_too_small"])

    def test_workflow_produces_consistent_results(self):
        """Same inputs should produce same outputs."""
        profile1 = self.profiler.profile(MEASUREMENTS["balanced"])
        profile2 = self.profiler.profile(MEASUREMENTS["balanced"])
        assert profile1["shape_class"] == profile2["shape_class"]
        results1 = self.catalog.retrieve({"shape_class": profile1["shape_class"], "k": 5})
        results2 = self.catalog.retrieve({"shape_class": profile2["shape_class"], "k": 5})
        assert len(results1) == len(results2)

    def test_workflow_all_shapes_have_recommendations(self):
        """Every shape should have at least one recommendation."""
        valid_shapes = ["pear", "hourglass", "apple", "athletic", "straight", "balanced"]
        for shape in valid_shapes:
            measurements = MEASUREMENTS[shape]
            profile = self.profiler.profile(measurements)
            results = self.catalog.retrieve({"shape_class": profile["shape_class"]})
            assert len(results) > 0, f"{shape} should have recommendations"

    @pytest.mark.parametrize("shape", sorted(k for k in MEASUREMENTS if not k.startswith("invalid")))
    def test_workflow_recommendations_match_size(self, shape):
        """Size recommendations from M3 should match available sizes (see above
        for why this runs over every body and uses the strict filter)."""
        profile = self.profiler.profile(MEASUREMENTS[shape])
        top_size = profile["size_recommendation_by_category"]["tops"]
        results = self.catalog.retrieve(
            {"shape_class": profile["shape_class"], "size": top_size}, min_results=0
        )
        for result in results:
            assert top_size in result["sizes"], f"Size {top_size} not in {result['sizes']}"

    def test_workflow_profile_data_completeness(self):
        """Profile should have all expected fields."""
        profile = self.profiler.profile(MEASUREMENTS["pear"])
        required_fields = ["shape_class", "ratios", "size_recommendation_by_category", "fit_notes", "profile_version"]
        for field in required_fields:
            assert field in profile, f"Missing field: {field}"
            assert profile[field] is not None

    def test_workflow_different_shapes_get_different_profiles(self):
        """Different measurements should produce different shapes."""
        pear_profile = self.profiler.profile(MEASUREMENTS["pear"])
        hourglass_profile = self.profiler.profile(MEASUREMENTS["hourglass"])
        apple_profile = self.profiler.profile(MEASUREMENTS["apple"])
        shapes = {pear_profile["shape_class"], hourglass_profile["shape_class"], apple_profile["shape_class"]}
        assert len(shapes) >= 3

    def test_workflow_mixed_filters_work_together(self):
        """Multiple filters should all apply (relaxation disabled to test strict AND-combination)."""
        profile = self.profiler.profile(MEASUREMENTS["pear"])
        results = self.catalog.retrieve({
            "shape_class": profile["shape_class"],
            "categories": ["Tops"],
            "preferred_colors": ["Black"],
            "fabrics": ["Cotton"],
            "k": 5,
        }, min_results=0)
        assert len(results) > 0
        for result in results:
            assert result["category"] == "Tops"
            assert "Black" in result["colors"]
            assert result["fabric"] == "Cotton"

    def test_workflow_recommendations_are_diverse(self):
        """Should retrieve different items, not duplicates."""
        profile = self.profiler.profile(MEASUREMENTS["balanced"])
        results = self.catalog.retrieve({"shape_class": profile["shape_class"], "k": 10})
        skus = [item["sku"] for item in results]
        assert len(skus) == len(set(skus)), "Duplicate items in results"

    def test_workflow_handles_empty_preferences(self):
        """Should handle empty/minimal preferences."""
        profile = self.profiler.profile(MEASUREMENTS["pear"])
        results = self.catalog.retrieve({"shape_class": profile["shape_class"]})
        assert len(results) > 0


class TestPhase1IntakeFlow:
    """Integration tests for Phase 1 intake orchestration workflow."""

    def test_phase1_full_intake_flow(self):
        """Customer completes full intake flow: consent → photo → measurements → profile → preferences."""
        from py_src.modules.m1_intake_orchestrator import IntakeOrchestrator

        orchestrator = IntakeOrchestrator()
        user_id = "intake_flow_user"

        # 1. Create session
        session = orchestrator.create_session(user_id=user_id)
        assert session.status == "initiated"

        # 2. Record consent
        session = orchestrator.record_consent(
            session.session_id,
            photo_consent=True,
            measurement_consent=True,
        )
        assert session.status == "photo_capture"

        # 3. Upload photo
        session = orchestrator.upload_photo(
            session.session_id,
            photo_ref="s3://bucket/photo.jpg",
            height_cm=165.0,
        )
        assert session.status == "measurement_extraction"

        # 4. Extract measurements (M2 → M3)
        session = orchestrator.extract_measurements(session.session_id)
        assert session.status == "profile_generation"
        assert session.body_measurements is not None
        assert session.shape_profile is not None

        # 5. Capture preferences
        session = orchestrator.capture_preferences(
            session.session_id,
            preferred_colors=["black", "navy"],
            preferred_silhouettes=["fitted"],
            occasions=["work"],
        )
        assert session.status == "complete"
        assert session.style_profile is not None

    def test_phase1_m2_m3_integration(self):
        """M2 measurements feed into M3 shape profiling."""
        from py_src.modules.m2_sizing_integration import SizingIntegration
        from py_src.modules.m3_body_shape_profiler import BodyShapeProfiler

        sizing = SizingIntegration()
        profiler = BodyShapeProfiler()

        # Extract measurements via M2
        measurements = sizing.extract_measurements(
            photo_ref="s3://bucket/photo.jpg",
            height_cm=165.0,
        )

        # Profile using M2 output
        profile = profiler.profile(measurements.to_dict())

        assert profile["shape_class"] in ["pear", "hourglass", "apple", "athletic", "straight", "balanced"]
        assert profile["ratios"] is not None
        assert len(profile["fit_notes"]) > 0

    def test_phase1_m3_m6_integration_via_intake(self):
        """M3 shape profile integrates with M6 for recommendations."""
        from py_src.modules.m1_intake_orchestrator import IntakeOrchestrator

        orchestrator = IntakeOrchestrator()
        user_id = "m3_m6_user"

        # Complete intake to get shape profile
        session = orchestrator.create_session(user_id=user_id)
        orchestrator.record_consent(
            session.session_id,
            photo_consent=True,
            measurement_consent=True,
        )
        orchestrator.upload_photo(session.session_id, "s3://bucket/photo.jpg")
        session = orchestrator.extract_measurements(session.session_id)

        # Shape profile should be available
        assert session.shape_profile is not None
        shape_class = session.shape_profile["shape_class"]
        assert shape_class is not None

        # Verify profiler is available for Phase 2 recommendations
        assert orchestrator.profiler.PROFILE_VERSION == "2.1.0"

    def test_phase1_preference_capture_via_intake(self):
        """M4 preference capture through intake flow."""
        from py_src.modules.m1_intake_orchestrator import IntakeOrchestrator

        orchestrator = IntakeOrchestrator()
        session = orchestrator.create_session(user_id="pref_capture_user")

        orchestrator.record_consent(
            session.session_id,
            photo_consent=True,
            measurement_consent=True,
        )
        orchestrator.upload_photo(session.session_id, "s3://bucket/photo.jpg")
        orchestrator.extract_measurements(session.session_id)

        # Set to preferences_capture state for testing
        session.status = "preferences_capture"

        session = orchestrator.capture_preferences(
            session.session_id,
            preferred_colors=["black"],
            preferred_silhouettes=["fitted"],
            occasions=["work"],
            coverage_prefs={"neckline": "moderate"},
            free_text_notes="Minimalist style",
        )

        assert session.style_profile is not None
        assert len(session.style_profile.preferred_colors) == 1
        assert session.style_profile.preferred_colors[0] == "black"

    def test_phase1_manual_fallback_flow(self):
        """Customer uses manual measurement entry when needed."""
        from py_src.modules.m1_intake_orchestrator import IntakeOrchestrator

        orchestrator = IntakeOrchestrator()
        session = orchestrator.create_session(user_id="manual_user")

        orchestrator.record_consent(
            session.session_id,
            photo_consent=True,
            measurement_consent=True,
        )
        orchestrator.upload_photo(session.session_id, "s3://bucket/photo.jpg")

        # Set high confidence threshold to force manual entry
        session = orchestrator.extract_measurements(
            session.session_id,
            confidence_threshold=0.99,
        )
        assert session.status == "manual_entry"

        # User provides manual measurements
        session = orchestrator.confirm_measurements(
            session.session_id,
            manual_overrides={
                "bust": 88.0,
                "waist": 70.0,
                "hips": 102.0,
                "height": 165.0,
            },
        )

        assert session.status == "preferences_capture"
        assert session.body_measurements is not None
        assert session.shape_profile is not None

    def test_phase1_consent_enforced_across_flow(self):
        """Consent is enforced throughout intake flow."""
        from py_src.modules.m1_intake_orchestrator import IntakeOrchestrator
        from py_src.utils.errors import GuardrailError

        orchestrator = IntakeOrchestrator()
        session = orchestrator.create_session(user_id="consent_user")

        # Can't proceed without consent
        with pytest.raises(GuardrailError):
            orchestrator.record_consent(
                session.session_id,
                photo_consent=False,
                measurement_consent=True,
            )

        # Properly recorded consent
        session = orchestrator.record_consent(
            session.session_id,
            photo_consent=True,
            measurement_consent=True,
        )
        assert orchestrator.consent_tracker.has_photo_consent("consent_user")
        assert orchestrator.consent_tracker.has_measurement_consent("consent_user")

    def test_phase1_event_log_tracks_intake(self):
        """Event log tracks all intake state transitions."""
        from py_src.modules.m1_intake_orchestrator import IntakeOrchestrator

        orchestrator = IntakeOrchestrator()
        session = orchestrator.create_session(user_id="event_log_user")

        orchestrator.record_consent(
            session.session_id,
            photo_consent=True,
            measurement_consent=True,
        )
        orchestrator.upload_photo(session.session_id, "s3://bucket/photo.jpg")

        session = orchestrator.get_session(session.session_id)
        events = session.event_log

        # Verify all transitions logged
        assert len(events) >= 2
        assert events[0]["from_state"] == "initiated"
        assert events[0]["to_state"] == "photo_capture"
        assert events[1]["from_state"] == "photo_capture"
        assert events[1]["to_state"] == "measurement_extraction"
