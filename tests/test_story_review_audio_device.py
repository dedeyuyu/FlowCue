# -*- coding: utf-8 -*-
"""Regression test for StoryReviewWidget audio output device tracking & change-only rate/mute updates."""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PyQt6.QtCore import QByteArray, QSettings
from PyQt6.QtWidgets import QApplication

from views.story_review_widget import StoryReviewWidget


class _FakeDevice:
    def __init__(self, dev_id: str, desc: str, *, is_null: bool = False):
        self._id = dev_id.encode("utf-8")
        self._desc = desc
        self._null = is_null

    def id(self):
        return QByteArray(self._id)

    def description(self):
        return self._desc

    def isNull(self):
        return self._null


class _FakeAudioOutput:
    def __init__(self, dev: _FakeDevice):
        self._dev = dev
        self._muted = False
        self._vol = 0.85
        self.set_device_calls: list[str] = []
        self.set_muted_calls: list[bool] = []
        self.set_vol_calls: list[float] = []

    def device(self):
        return self._dev

    def setDevice(self, dev: _FakeDevice):
        self._dev = dev
        self.set_device_calls.append(dev.description())

    def isMuted(self):
        return self._muted

    def setMuted(self, m: bool):
        self._muted = bool(m)
        self.set_muted_calls.append(bool(m))

    def volume(self):
        return self._vol

    def setVolume(self, v: float):
        self._vol = float(v)
        self.set_vol_calls.append(float(v))


class _FakePlayer:
    def __init__(self):
        self._rate = 1.0
        self.set_rate_calls: list[float] = []

    def playbackRate(self):
        return self._rate

    def setPlaybackRate(self, r: float):
        self._rate = float(r)
        self.set_rate_calls.append(float(r))


class TestStoryReviewAudioDevice(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self._orig_settings = QSettings("FlowCue", "StoryQuickReview").value("audio_device_id", "")

    def tearDown(self):
        s = QSettings("FlowCue", "StoryQuickReview")
        if self._orig_settings:
            s.setValue("audio_device_id", self._orig_settings)
        else:
            s.remove("audio_device_id")

    def test_audio_device_combo_follows_default_and_rebinds_on_change(self):
        dev_buds = _FakeDevice("id_buds", "Headphones (Galaxy Buds3)")
        dev_bose = _FakeDevice("id_bose", "Bose SoundLink")
        dev_ug = _FakeDevice("id_ug", "UG34")
        state = {"default": dev_buds, "all": [dev_buds, dev_ug]}

        with (
            patch("views.story_review_widget.QMediaDevices.defaultAudioOutput", side_effect=lambda: state["default"]),
            patch("views.story_review_widget.QMediaDevices.audioOutputs", side_effect=lambda: list(state["all"])),
        ):
            w = StoryReviewWidget()
            try:
                # Defaults to auto-follow Windows default
                self.assertEqual(w._audio_device_id, "")
                self.assertIn("Galaxy Bud", w.cmb_audio_device.itemText(0))

                fake_hover_ao = _FakeAudioOutput(dev_ug)
                fake_main_ao = _FakeAudioOutput(dev_ug)
                fake_player = _FakePlayer()
                w._hover_audio = fake_hover_ao
                w._audio = fake_main_ao
                w._hover_player = fake_player

                # Switching Windows default / connecting Bose SoundLink updates combo & rebinds both outputs
                state["default"] = dev_bose
                state["all"] = [dev_bose, dev_buds, dev_ug]
                w._on_audio_outputs_changed()
                self.assertIn("Bose", w.cmb_audio_device.itemText(0))
                self.assertEqual(fake_hover_ao.set_device_calls, ["Bose SoundLink"])
                self.assertEqual(fake_main_ao.set_device_calls, ["Bose SoundLink"])

                # Explicitly pinning to Galaxy Buds3 persists & forces rebind
                idx_buds = next(i for i in range(w.cmb_audio_device.count()) if w.cmb_audio_device.itemData(i) == "id_buds")
                w.cmb_audio_device.setCurrentIndex(idx_buds)
                self.assertEqual(w._audio_device_id, "id_buds")
                self.assertEqual(fake_hover_ao.set_device_calls[-1], "Headphones (Galaxy Buds3)")

                # If pinned device goes offline, falls back cleanly to Windows default (Bose)
                state["all"] = [dev_bose, dev_ug]
                w._on_audio_outputs_changed()
                self.assertEqual(w.cmb_audio_device.itemText(w.cmb_audio_device.currentIndex()), "原设备(离线)")
                self.assertEqual(fake_hover_ao.set_device_calls[-1], "Bose SoundLink")

                # _apply_live_rate_and_mute only updates changed values (avoids QFFmpegResampler churn)
                fake_hover_ao.set_muted_calls.clear()
                fake_player.set_rate_calls.clear()
                w.chk_hover_sound.setChecked(True)
                w.cmb_hover_speed.setCurrentText("2x")
                w._apply_live_rate_and_mute("video")
                w._apply_live_rate_and_mute("video")
                self.assertEqual(fake_hover_ao.set_muted_calls, [])  # already False
                self.assertEqual(fake_player.set_rate_calls, [2.0])  # applied once, not twice
            finally:
                w.cleanup()
                w.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
