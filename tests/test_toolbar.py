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
        self.position = 37
        self.seeks = []
    def get_playing_entry(self): return self.entry
    def get_playing_source(self): return self.source
    def get_property(self, name): return False
    def get_playing_time(self): return self.position
    def set_playing_time(self, position):
        self.position = position
        self.seeks.append(position)
        return True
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
class Dialog:
    def __init__(self, **kwargs):
        self.callback = None
        self.destroyed = False
        self.buttons = {}
        self.sensitive = {}
    def format_secondary_text(self, text): self.detail = text
    def add_button(self, label, response): self.buttons[response] = label
    def set_response_sensitive(self, response, enabled): self.sensitive[response] = enabled
    def set_default_response(self, response): self.default = response
    def connect(self, signal, callback): self.callback = callback
    def show_all(self): pass
    def destroy(self): self.destroyed = True
    def respond(self, response): self.callback(self, response)
repo.Gtk = NS(MessageDialog=Dialog, MessageType=NS(QUESTION=1),
              ButtonsType=NS(NONE=0), ResponseType=NS(CANCEL=0, ACCEPT=1, APPLY=2))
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
        c.shell = NS(props=NS(window=None, selected_page=self.music,
                              display_page_tree=NS(select=self.pages.append)))
        old = m.random.shuffle
        m.random.shuffle = lambda order: order.reverse()
        self.addCleanup(setattr, m.random, "shuffle", old)
        c.key = lambda source: self.key if source is self.music else ('playlist', 'Other') if source is self.other else None
        c.resolve = lambda key: self.music if key == self.key else self.other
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

    def finish_play(self):
        uri, source = self.c.player.plays[-1]
        self.c.player.source = source
        self.c.player.entry = Entry(uri)
        self.c.player.position = 0
        self.c.song_changed(self.c.player, self.c.player.entry)
        self.assertIsNone(self.c.pending_start)

    def test_enable_live_restarts_with_fresh_order(self):
        self.live()
        self.toggle()
        self.assertEqual(self.c.mode(), 'shuffle')
        self.assertEqual(self.c.player.plays, [('c', self.music)])
        self.finish_play()
        self.assertEqual(self.c.deck.current, 'c')
        self.assertEqual(self.c.position, 0)
        self.assertEqual(self.c.deck.history, ['c'])
        d = self.c.deck
        self.toggle()
        self.assertEqual(self.c.mode(), 'linear')
        self.assertIs(self.c.deck, d)
        self.assertEqual(len(self.c.player.plays), 1)

    def test_saved_membership_replaced_after_confirmation(self):
        d = self.c.deck = m.Deck(self.key, ['a','b'], ['a'], 0)
        self.live('b')
        self.toggle()
        self.assertIs(self.c.deck, d)
        self.assertFalse(self.c.player.plays)
        self.c.dialog.respond(m.Gtk.ResponseType.ACCEPT)
        self.finish_play()
        self.assertNotEqual(self.c.deck.generation, d.generation)
        self.assertEqual(self.c.deck.order, ['c','b','a'])
        self.assertEqual(self.c.deck.history, ['c'])

    def test_outside_saved_requires_confirmation(self):
        d = self.c.deck = m.Deck(self.key, ['a','c'], ['a'], 0)
        self.live()
        self.toggle()
        self.assertIs(self.c.deck, d)
        self.assertEqual(self.c.mode(), 'linear')
        self.assertFalse(self.c.player.plays)
        dialog = self.c.dialog
        self.assertEqual(dialog.default, m.Gtk.ResponseType.CANCEL)
        dialog.respond(m.Gtk.ResponseType.CANCEL)
        self.assertTrue(dialog.destroyed)
        self.assertIsNone(self.c.dialog)
        self.assertIs(self.c.deck, d)
        self.assertFalse(self.c.player.plays)

    def saved_deck(self):
        d = self.c.deck = m.Deck(self.key, ['c','a','b'], ['c','a'], 1)
        self.c.position = 81
        return d

    def assert_saved_resume(self, deck):
        self.assertIs(self.c.deck, deck)
        self.assertEqual(self.c.player.plays, [('a', self.music)])
        self.assertEqual(self.c.mode(), 'shuffle')
        self.assertEqual(self.c.pending_seek[:3], (self.music, 'a', 81))
        self.finish_play()
        self.assertEqual(self.c.finish_seek(), m.GLib.SOURCE_REMOVE)
        self.assertEqual(self.c.player.seeks, [81])
        self.assertEqual(deck.order, ['c','a','b'])
        self.assertEqual(deck.history, ['c','a'])
        self.assertEqual(deck.cursor, 1)

    def test_toolbar_resume_preserves_order_and_bookmark(self):
        d = self.saved_deck()
        self.toggle()
        dialog = self.c.dialog
        self.assertEqual(dialog.buttons[m.Gtk.ResponseType.APPLY], 'Resume Existing Shuffle')
        self.assertEqual(dialog.buttons[m.Gtk.ResponseType.ACCEPT], 'Start New Shuffle')
        self.assertTrue(dialog.sensitive[m.Gtk.ResponseType.APPLY])
        self.assertTrue(dialog.sensitive[m.Gtk.ResponseType.ACCEPT])
        self.assertFalse(self.c.player.plays)
        dialog.respond(m.Gtk.ResponseType.APPLY)
        self.assert_saved_resume(d)

    def group_page(self, name):
        page = NS(props=NS(name=name))
        self.c.shell.props.selected_page = page
        self.c.player.source = page
        self.live('b')
        # Even a stale Music selection or fallback queue window must not
        # permit creating a new track shuffle on another queue page.
        self.c.last_source = self.music
        self.c.queue_window = object()

    def test_album_queue_can_resume_but_cannot_start_new(self):
        d = self.saved_deck()
        self.group_page('Album Shuffle Queue')
        self.toggle()
        self.assertTrue(self.c.dialog.sensitive[m.Gtk.ResponseType.APPLY])
        self.assertFalse(self.c.dialog.sensitive[m.Gtk.ResponseType.ACCEPT])
        self.c.dialog.respond(m.Gtk.ResponseType.APPLY)
        self.assert_saved_resume(d)

    def test_folder_queue_can_resume_but_cannot_start_new(self):
        d = self.saved_deck()
        self.group_page('Folder Shuffle Queue')
        self.toggle()
        self.assertTrue(self.c.dialog.sensitive[m.Gtk.ResponseType.APPLY])
        self.assertFalse(self.c.dialog.sensitive[m.Gtk.ResponseType.ACCEPT])
        self.c.dialog.respond(m.Gtk.ResponseType.APPLY)
        self.assert_saved_resume(d)

    def test_group_queue_disabled_new_response_is_ignored(self):
        d = self.saved_deck()
        self.group_page('Folder Shuffle Queue')
        self.toggle()
        self.c.dialog.respond(m.Gtk.ResponseType.ACCEPT)
        self.assertIs(self.c.deck, d)
        self.assertEqual(self.c.mode(), 'linear')
        self.assertFalse(self.c.player.plays)

    def test_group_queue_no_saved_deck(self):
        messages = []
        self.c.message = lambda *args: messages.append(args)
        for name in ('Album Shuffle Queue', 'Folder Shuffle Queue'):
            with self.subTest(name=name):
                self.group_page(name)
                self.toggle()
                self.assertIn('no saved Track Shuffle', messages[-1][1])
                self.assertIsNone(self.c.deck)
                self.assertIsNone(self.c.dialog)
                self.assertEqual(self.c.mode(), 'linear')
                self.assertFalse(self.c.player.plays)

    def test_saved_deck_without_bookmark_disables_resume(self):
        d = self.c.deck = m.Deck(self.key, ['a','b'])
        self.toggle()
        self.assertFalse(self.c.dialog.sensitive[m.Gtk.ResponseType.APPLY])
        self.assertTrue(self.c.dialog.sensitive[m.Gtk.ResponseType.ACCEPT])
        self.c.dialog.respond(m.Gtk.ResponseType.APPLY)
        self.assertIs(self.c.deck, d)
        self.assertFalse(self.c.player.plays)
        self.assertEqual(self.c.mode(), 'linear')

    def test_completed_deck_still_offers_resume(self):
        d = self.c.deck = m.Deck(self.key, ['a','b'], ['a','b'], 1)
        self.toggle()
        self.assertTrue(self.c.dialog.sensitive[m.Gtk.ResponseType.APPLY])
        self.assertTrue(self.c.dialog.sensitive[m.Gtk.ResponseType.ACCEPT])
        self.c.dialog.respond(m.Gtk.ResponseType.CANCEL)
        self.assertIs(self.c.deck, d)

    def test_new_shuffle_uses_selected_playlist_not_playing_source(self):
        d = self.saved_deck()
        self.live('b')
        self.c.shell.props.selected_page = self.other
        self.c.snapshot = lambda source: ['x','y'] if source is self.other else ['a','b','c']
        self.toggle()
        self.assertTrue(self.c.dialog.sensitive[m.Gtk.ResponseType.ACCEPT])
        self.c.dialog.respond(m.Gtk.ResponseType.ACCEPT)
        self.assertEqual(self.c.player.plays, [('y', self.other)])
        self.finish_play()
        self.assertEqual(self.c.deck.source, ('playlist', 'Other'))
        self.assertEqual(self.c.deck.order, ['y','x'])
        self.assertNotEqual(self.c.deck.generation, d.generation)

    def test_own_queue_page_can_start_new_from_last_source(self):
        self.saved_deck()
        self.c.queue_page = object()
        self.c.shell.props.selected_page = self.c.queue_page
        self.c.last_source = self.music
        self.toggle()
        self.assertTrue(self.c.dialog.sensitive[m.Gtk.ResponseType.ACCEPT])

    def test_same_first_track_restarts_at_zero(self):
        self.live('c')
        self.toggle()
        self.assertEqual(self.c.player.seeks, [0])
        self.finish_play()
        self.assertEqual(self.c.position, 0)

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

    def test_stopped_saved_replaced_with_repeat(self):
        self.c.settings.value = 'linear-loop'
        d = self.c.deck = m.Deck(self.key, ['a','b','c'], ['b'], 0)
        self.c.position = 50
        self.toggle()
        self.assertIs(self.c.deck, d)
        self.c.dialog.respond(m.Gtk.ResponseType.ACCEPT)
        self.assertFalse(self.c.player.plays)
        self.c.toolbar_play(None, None)
        self.assertEqual(self.c.player.plays, [('c', self.music)])
        self.finish_play()
        self.assertIsNone(self.c.pending_seek)
        self.assertEqual(self.c.position, 0)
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
        self.c.load()
        self.assertIsNone(self.c.deck)
        self.toggle()
        self.assertEqual(self.c.mode(), 'shuffle')
        self.assertEqual(self.c.deck.order, ['c','b','a'])
        self.assertFalse(self.c.player.plays)

    def test_no_selection(self):
        self.c.shell.props.selected_page = None
        messages = []
        self.c.message = lambda *args: messages.append(args)
        self.toggle()
        self.assertEqual(messages[0][0], 'No selection')
        self.assertEqual(self.c.mode(), 'linear')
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
        self.finish_play()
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
        self.assertEqual(len(self.c.player.plays), 1)

    def test_change_state_toggle(self):
        self.live()
        self.c.shuffle_state_requested(None, NS(get_boolean=lambda: True))
        self.finish_play()
        self.assertEqual(self.c.mode(), 'shuffle')
        self.c.shuffle_state_requested(None, NS(get_boolean=lambda: False))
        self.assertEqual(self.c.mode(), 'linear')
        self.assertEqual(len(self.c.player.plays), 1)

if __name__ == '__main__':
    unittest.main()
