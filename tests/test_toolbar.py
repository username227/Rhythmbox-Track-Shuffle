"""Mocked GI regression tests for explicit toolbar shuffle transitions."""
import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace as NS

class Object: pass
class Activatable: pass
class Entry:
    def __init__(self, uri): self.uri = uri
    def get_string(self, prop): return self.uri

class Player:
    def __init__(self, source):
        self.source, self.entry = source, None
        self.plays, self.selected = [], None
    def get_playing_entry(self): return self.entry
    def get_playing_source(self): return self.source
    def get_property(self, name): return False
    def get_playing_time(self): return 37
    def set_selected_source(self, source): self.selected = source
    def play_entry(self, entry, source): self.plays.append((entry.uri, source))
    def get_playing(self): return True
    def playpause(self): raise AssertionError('unexpected pause or play')

class Settings:
    def __init__(self, controller): self.value, self.c = 'linear', controller
    def get_string(self, key): return self.value
    def set_string(self, key, value):
        self.value = value
        self.c.changed_mode()

class Action:
    def __init__(self): self.enabled, self.calls, self.state = True, [], None
    def get_state(self): return self.state
    def set_state(self, state): self.state = state
    def set_enabled(self, enabled): self.enabled = enabled
    def get_enabled(self): return self.enabled
    def get_parameter_type(self): return None
    def activate(self, parameter): self.calls.append(parameter)
    def connect(self, *_): return 1

gi = ModuleType('gi')
repo = ModuleType('gi.repository')
gi.repository = repo
repo.GObject = NS(Object=Object, property=lambda **kwargs: None)
repo.Peas = NS(Activatable=Activatable)
repo.Gio = NS(SimpleAction=NS(new=lambda *_: Action()))
repo.GLib = NS(SOURCE_REMOVE=False, SOURCE_CONTINUE=True,
              Variant=lambda _type, value: NS(get_boolean=lambda: value),
              source_remove=lambda _: None, timeout_add=lambda *args: 123)
repo.Gtk = NS()
repo.RB = NS(RhythmDBPropType=NS(LOCATION='LOCATION'))
old_gi = {name: sys.modules.get(name) for name in ('gi', 'gi.repository')}
sys.modules['gi'] = gi
sys.modules['gi.repository'] = repo
root = Path(__file__).resolve().parent
path = root / 'trackshuffle.py'
if not path.exists():
    path = root.parent / 'trackshuffle' / 'trackshuffle.py'
spec = importlib.util.spec_from_file_location('trackshuffle', path)
m = importlib.util.module_from_spec(spec)
try:
    spec.loader.exec_module(m)
finally:
    for name, original in old_gi.items():
        if original is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = original

class Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        m.STATE = Path(self.tmp.name)
        m.PENDING = m.STATE / 'pending.json'
        self.c = c = m.TrackShuffle()
        c.active = True
        self.music = object()
        self.other = object()
        self.key = ('library', 'Music')
        c.player = Player(self.music)
        c.settings = Settings(c)
        self.pages = []
        c.shell = NS(props=NS(display_page_tree=NS(select=self.pages.append)))
        c.key = lambda source: self.key if source is self.music else ('playlist', 'Other') if source is self.other else None
        c.resolve = lambda key: self.music if key == self.key else self.other
        c.selection_source = lambda: self.music
        c.snapshot = lambda source: ['a', 'b', 'c']
        c.lookup = Entry
        c.cancel_session_restore = lambda: None
        c.refresh_queue = lambda: None
        c.message = lambda *args: self.fail(str(args))
        c.action = Action()
        self.actions = {'play': Action()}
        c.app = NS(lookup_action=self.actions.get, remove_action=self.actions.pop,
                   add_action=lambda action: self.actions.update(play=action))
        self.old_play = self.actions['play']
        c.install_play_action()

    def live(self, uri='b'):
        self.c.player.entry = Entry(uri)

    def toggle(self): self.c.toggle(None, None)

    def test_enable_live_no_restart_and_position(self):
        self.live()
        self.toggle()
        self.assertEqual(self.c.mode(), 'shuffle')
        self.assertEqual(self.c.deck.current, 'b')
        self.assertEqual(self.c.position, 37)
        self.assertFalse(self.c.player.plays)
        self.assertNotEqual(self.c.candidate(self.music)[2], 'b')
        self.toggle()
        self.assertEqual(self.c.mode(), 'linear')
        self.assertEqual(self.c.deck.current, 'b')
        self.assertFalse(self.c.player.plays)
        self.assertEqual(self.pages, [])

    def test_saved_membership_is_preserved(self):
        self.c.deck = m.Deck(self.key, ['a','b','c'], ['a'], 0)
        self.live('b')
        self.toggle()
        self.assertEqual(self.c.deck.history, ['a','b'])
        self.assertEqual(self.c.deck.order, ['a','b','c'])
        self.assertFalse(self.c.player.plays)

    def test_outside_saved_requires_confirmation(self):
        d = self.c.deck = m.Deck(self.key, ['a','c'], ['a'], 0)
        self.live()
        calls = []
        self.c.confirm_replace = lambda *args: calls.append(args)
        self.toggle()
        self.assertEqual(calls, [('toolbar', self.music)])
        self.assertIs(self.c.deck, d)
        self.assertEqual(self.c.mode(), 'linear')
        self.assertFalse(self.c.player.plays)
        self.c.start_toolbar_shuffle(self.music)
        self.assertEqual(self.c.deck.current, 'b')
        self.assertFalse(self.c.player.plays)

    def test_stopped_new_arm_and_play(self):
        # Force a deterministic permutation with a different first track.
        old = m.random.shuffle
        m.random.shuffle = lambda order: order.reverse()
        self.addCleanup(setattr, m.random, 'shuffle', old)
        self.toggle()
        self.assertEqual(self.c.mode(), 'shuffle')
        self.assertFalse(self.c.player.plays)
        self.c.toolbar_play(None, None)
        self.assertEqual(self.c.player.plays, [('c', self.music)])
        self.assertEqual(self.old_play.calls, [])
        self.c.player.entry = Entry('c')
        self.c.song_changed(self.c.player, self.c.player.entry)
        self.assertEqual(self.c.deck.current, 'c')
        self.assertEqual(self.c.mode(), 'shuffle')

    def test_stopped_saved_resumes_with_repeat(self):
        self.c.settings.value = 'linear-loop'
        self.c.deck = m.Deck(self.key, ['a','b','c'], ['b'], 0)
        self.c.position = 50
        self.toggle()
        self.assertFalse(self.c.player.plays)
        self.c.toolbar_play(None, None)
        self.assertEqual(self.c.player.plays, [('b', self.music)])
        self.assertEqual(self.c.pending_seek[2], 50)
        self.assertEqual(self.c.mode(), 'random-by-age-and-rating')

    def test_native_play_forwards_when_not_armed(self):
        self.c.toolbar_play(None, None)
        self.assertEqual(self.old_play.calls, [None])
        self.c.restore_play_action()
        self.assertIs(self.actions['play'], self.old_play)

    def test_stale_song_cannot_suspend_but_actual_outside_can(self):
        self.c.deck = m.Deck(self.key, ['a','b'], ['b'], 0)
        self.c.settings.value = 'shuffle'
        self.live('b')
        self.c.song_changed(self.c.player, Entry('c'))
        self.assertEqual(self.c.mode(), 'shuffle')
        self.live('c')
        self.c.song_changed(self.c.player, Entry('c'))
        self.assertEqual(self.c.mode(), 'linear')
        self.assertEqual(self.c.deck.current, 'b')

    def test_unreadable_saved_state(self):
        (m.STATE / 'deck.json').write_text('invalid')
        opened = []
        self.c.open_queue = lambda: opened.append(True)
        self.toggle()
        self.assertEqual(opened, [True])
        self.assertEqual(self.c.mode(), 'linear')

    def test_no_selection(self):
        self.c.selection_source = lambda: None
        opened = []
        self.c.open_queue = lambda: opened.append(True)
        self.toggle()
        self.assertEqual(opened, [True])
        self.assertFalse(self.c.player.plays)

    def test_busy_and_dialog_guards(self):
        self.live()
        for field in ('pending_start', 'pending_seek'):
            setattr(self.c, field, object())
            self.toggle()
            setattr(self.c, field, None)
        shown = []
        self.c.dialog = NS(present=lambda: shown.append(True))
        self.toggle()
        self.assertEqual(shown, [True])
        self.assertEqual(self.c.mode(), 'linear')
        self.assertFalse(self.c.player.plays)

    def test_explicit_suspend_preserves_deck_and_hides_queue(self):
        self.live()
        self.toggle()
        d = self.c.deck
        hidden = []
        self.c.shell.props.library_source = self.music
        self.c.queue_window = NS(hide=lambda: hidden.append(True))
        self.c.settings.value = 'random-by-age-and-rating'
        self.c.suspend()
        self.assertIs(self.c.deck, d)
        self.assertEqual(self.c.mode(), 'linear-loop')
        self.assertEqual(self.pages, [self.music])
        self.assertEqual(hidden, [True])
        self.assertFalse(self.c.player.plays)

    def test_change_state_toggle(self):
        self.live()
        self.c.shuffle_state_requested(None, NS(get_boolean=lambda: True))
        self.assertEqual(self.c.mode(), 'shuffle')
        self.c.shuffle_state_requested(None, NS(get_boolean=lambda: False))
        self.assertEqual(self.c.mode(), 'linear')
        self.assertFalse(self.c.player.plays)

if __name__ == '__main__':
    unittest.main()
