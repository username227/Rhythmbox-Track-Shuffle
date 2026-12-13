"""Regression tests for the actual Track Shuffle toolbar dispatch."""
import ast
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock

source = Path(__file__).resolve().parents[1] / 'trackshuffle' / 'trackshuffle.py'
methods = {n.name:n for n in ast.walk(ast.parse(source.read_text())) if isinstance(n, ast.FunctionDef)}
state_file = Mock()
namespace = {'STATE': Mock(), 'MODES': ('shuffle', 'random-by-age-and-rating')}
namespace['STATE'].__truediv__ = Mock(return_value=state_file)
exec(compile(ast.Module(body=[methods['toggle'], methods['suspend']], type_ignores=[]), str(source), 'exec'), namespace)
toggle = namespace['toggle']
suspend = namespace['suspend']


class ToolbarTests(TestCase):
    def setUp(self):
        state_file.exists.return_value = False
        self.c = Mock()
        self.c.active = True
        self.c.queue_window = None
        self.c.dialog = self.c.pending_start = self.c.pending_seek = self.c.deck = None
        self.c.selection_source.return_value = 'Music'

    def test_existing_deck_resumes_without_navigation(self):
        self.c.deck = Mock(current='file:///track.flac')
        toggle(self.c, None, None)
        self.c.resume.assert_called_once_with()
        self.c.open_queue.assert_not_called()
        self.c.start_new.assert_not_called()

    def test_first_shuffle(self):
        toggle(self.c, None, None)
        self.c.start_new.assert_called_once_with('Music')

    def test_no_selection(self):
        self.c.selection_source.return_value = None
        toggle(self.c, None, None)
        self.c.open_queue.assert_called_once_with()
        self.c.start_new.assert_not_called()

    def test_unreadable_saved_state(self):
        state_file.exists.return_value = True
        toggle(self.c, None, None)
        self.c.open_queue.assert_called_once_with()
        self.c.start_new.assert_not_called()

    def test_existing_deck_without_bookmark(self):
        self.c.deck = Mock(current=None)
        toggle(self.c, None, None)
        self.c.open_queue.assert_called_once_with()
        self.c.start_new.assert_not_called()

    def test_busy_transition(self):
        for field in ('pending_start', 'pending_seek'):
            setattr(self.c, field, object())
            toggle(self.c, None, None)
            setattr(self.c, field, None)
        self.c.resume.assert_not_called()
        self.c.start_new.assert_not_called()
        self.c.abort_start.assert_not_called()

    def test_existing_confirmation_is_preserved(self):
        self.c.dialog = Mock()
        toggle(self.c, None, None)
        self.c.dialog.present.assert_called_once_with()
        self.c.resume.assert_not_called()

    def test_suspend_preserves_deck(self):
        deck = self.c.deck = object()
        for mode, expected in [('shuffle', 'linear'), ('random-by-age-and-rating', 'linear-loop')]:
            self.c.mode.return_value = mode
            suspend(self.c)
            self.c.settings.set_string.assert_called_with('play-order', expected)
            self.assertIs(self.c.deck, deck)
        self.assertEqual(self.c.checkpoint.call_count, 2)
        self.c.shell.props.display_page_tree.select.assert_called_with(self.c.shell.props.library_source)
        self.c.player.play_entry.assert_not_called()

    def test_suspend_hides_fallback_queue_window(self):
        self.c.mode.return_value = 'shuffle'
        self.c.queue_window = Mock()
        suspend(self.c)
        self.c.queue_window.hide.assert_called_once_with()
