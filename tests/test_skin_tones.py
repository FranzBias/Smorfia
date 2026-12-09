import json
import unittest
from pathlib import Path
from types import MethodType
from unittest.mock import Mock, patch

import smorfia


class SkinToneTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        database = Path(smorfia.BASE_DIR) / "emoji_data.json"
        cls.data = json.loads(database.read_text(encoding="utf-8"))

    def setUp(self):
        self.picker = Mock(
            current_skin_tone=5, buffer_emojis=[], auto_paste_available=False,
            auto_paste_enabled=False, target_window=None, plasma_paste=None,
            wayland_session=False,
        )
        for method in (
            "normalize_skin_tones", "strip_skin_tones", "skin_tone_key",
            "apply_skin_tone_to_char", "update_recent", "index_personal_keywords",
        ):
            setattr(self.picker, method, MethodType(getattr(smorfia.Smorfia, method), self.picker))
        self.picker.normalize_skin_tones(self.data)

    def test_exact_variants_from_the_shipped_database(self):
        for base, toned in (("👩‍💻", "👩🏿‍💻"), ("✌️", "✌🏿"), ("👍", "👍🏿")):
            with self.subTest(base=base):
                self.assertEqual(self.picker.apply_skin_tone_to_char(base), toned)
        for base in ("👤", "🍔"):
            self.assertEqual(self.picker.apply_skin_tone_to_char(base), base)

    def test_default_selection_preserves_emoji_presentation(self):
        self.picker.current_skin_tone = 0
        self.assertEqual(self.picker.apply_skin_tone_to_char("✌️"), "✌️")

    def test_mixed_variants_are_not_used_for_a_single_tone(self):
        only_variant = "🫱🏻‍🫲🏼"
        self.picker.normalize_skin_tones([{"char": only_variant}])
        self.assertEqual(self.picker.apply_skin_tone_to_char("🫱‍🫲"), only_variant)
        self.picker.current_skin_tone = 0
        self.assertEqual(self.picker.apply_skin_tone_to_char("🫱‍🫲"), only_variant)

    def test_reloading_data_rebuilds_the_variant_lookup(self):
        data = [{"char": "✌️"}, {"char": "✌🏿"}]
        self.picker.normalize_skin_tones(data)
        self.assertEqual(data[1]["char"], "✌🏿")
        self.assertEqual(self.picker.apply_skin_tone_to_char("✌️"), "✌🏿")
        self.picker.normalize_skin_tones(data[:1])
        self.assertEqual(self.picker.apply_skin_tone_to_char("✌️"), "✌️")

    def test_canonical_row_keeps_legacy_favorites_and_personal_tags(self):
        data = [{"char": "✌🏿"}, {"char": "✌️", "names": {"en": "victory hand"}}]
        self.picker.emoji_list = self.picker.normalize_skin_tones(data)
        self.picker.favorites_set = {"✌"}
        self.picker.translations = {"by_char": {
            "✌": {"keywords": {"en": ["legacy"]}},
            "✌️": {"keywords": {"en": ["peace"]}},
        }}
        smorfia.Smorfia.apply_favorites_to_emoji_list(self.picker)
        smorfia.Smorfia.apply_translations_to_emoji_list(self.picker)

        self.assertEqual(len(self.picker.emoji_list), 1)
        row = self.picker.emoji_list[0]
        self.assertEqual(row["char"], "✌️")
        self.assertEqual(row["names"]["en"], "victory hand")
        self.assertTrue(row["favorite"])
        self.assertEqual(self.picker.favorites_set, {"✌️"})
        self.assertEqual(row["keywords"]["en"], ["legacy", "peace"])
        self.assertEqual(smorfia.Smorfia.get_custom_keywords(self.picker, row), ["legacy", "peace"])

    def test_buffer_and_clipboard_use_the_same_sequences(self):
        self.picker.recent_list, self.picker.max_recent = [], 20
        smorfia.Smorfia.add_to_buffer(self.picker, {"char": "👩‍💻"})
        self.assertEqual(self.picker.buffer_emojis, ["👩🏿‍💻"])
        with patch.object(smorfia.Gtk, "Clipboard") as clipboard:
            smorfia.Smorfia.finalize_and_paste(self.picker, {"char": "✌️"})
        clipboard.get.return_value.set_text.assert_called_once_with("👩🏿‍💻✌🏿", -1)
        self.picker.close_app.assert_called_once()

    def test_recent_history_matches_legacy_and_new_sequences(self):
        self.picker.recent_list, self.picker.max_recent = ["🍔", "✌️🏿", "✌🏻"], 20
        self.picker.update_recent("✌🏿")
        self.assertEqual(self.picker.recent_list, ["✌🏿", "🍔"])
        self.assertEqual(self.picker.recent_set, {"✌", "🍔"})

        victory, burger = Mock(item={"char": "✌️"}), Mock(item={"char": "🍔"})
        self.picker.search_entry.get_text.return_value = ""
        self.picker.category_combo.get_active_id.return_value = "Recent"
        self.picker.flowbox.get_children.return_value = [burger, victory]
        smorfia.Smorfia.on_filter_changed(self.picker)
        victory.set_visible.assert_called_once_with(True)
        self.assertEqual(self.picker.flowbox.add.call_args_list[0].args[0], victory)
