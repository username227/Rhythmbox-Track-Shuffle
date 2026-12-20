"""Track Shuffle 1.1.0 for Rhythmbox 3.5.x / GTK3.

A native play-order replacement. Never replaces a source's query model or edits
playlist membership. The deck is a snapshot of track URIs, not a GTK model.
"""
import json
import logging
import os
import random
import tempfile
import time
import uuid
from pathlib import Path

from gi.repository import Gio, GLib, GObject, Gtk, Peas, RB

VERSION = '1.0.1-test1'
LOG = logging.getLogger('rhythmbox-track-shuffle')
ROOT = Path(os.environ.get('XDG_STATE_HOME') or Path.home() / '.local/state')
STATE = ROOT / 'rhythmbox-track-shuffle'
PENDING = ROOT / 'rhythmbox-session-restore' / 'pending-resume.json'
MODES = ('shuffle', 'random-by-age-and-rating')
NATIVE = {'shuffle': ('RBShufflePlayOrder', 'Shuffle'),
          'random-by-age-and-rating': ('RBRandomPlayOrderByAgeAndRating',
                                       'Random by time since last play and rating')}
GROUP_MODES = {'Continuous Album Shuffle', 'Continuous Folder Shuffle'}
_CONTROLLER = None
_ORDER_TYPE = None
_PAGE_TYPE = None


def read_json(path):
    try:
        with path.open(encoding='utf-8') as f:
            return json.load(f)
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        LOG.exception('Cannot read %s', path)
        return None


def write_json(path, data):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8',
                                         dir=path.parent, delete=False) as f:
            tmp = Path(f.name)
            json.dump(data, f, ensure_ascii=False, separators=(',', ':'))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def uri(entry):
    return entry.get_string(RB.RhythmDBPropType.LOCATION) if entry is not None else None


class Deck:
    """Independent shuffle order with actual-play commits and reversible history.

    A preview never consumes a track. Explicit Previous/selection can revisit a
    song; automatic forward playback exhausts the deck before a new cycle.
    """
    def __init__(self, source, order, history=None, cursor=-1, generation=None):
        self.source = source
        self.order = list(dict.fromkeys(order))
        if not self.order or any(not isinstance(x, str) or not x for x in self.order):
            raise ValueError('invalid track list')
        self.members = set(self.order)
        self.history = list(history or [])
        if any(x not in self.members for x in self.history):
            raise ValueError('history outside deck')
        if not isinstance(cursor, int) or not -1 <= cursor < len(self.history):
            raise ValueError('invalid cursor')
        if self.history and cursor < 0:
            raise ValueError('invalid history cursor')
        self.cursor = cursor
        self.heard = set(self.history)
        self.head = 0
        self.generation = generation or uuid.uuid4().hex
        self.cycle = None
        self._advance_head()

    @classmethod
    def create(cls, source, tracks, current=None):
        order = list(dict.fromkeys(tracks))
        if current and current not in order:
            order.append(current)
        random.shuffle(order)
        obj = cls(source, order)
        if current:
            obj.commit(current)
        return obj

    @classmethod
    def restore(cls, data):
        if not isinstance(data, dict) or data.get('version') != 1:
            raise ValueError('unsupported state')
        source = data['source']
        if not isinstance(source, list) or len(source) != 2 or source[0] not in ('library', 'playlist') or not isinstance(source[1], str):
            raise ValueError('invalid source')
        if not isinstance(data['order'], list) or not isinstance(data['history'], list):
            raise ValueError('invalid order/history')
        return cls(tuple(source), data['order'], data['history'], data['cursor'], data['generation'])

    def serialize(self):
        return {'version': 1, 'source': list(self.source), 'order': self.order,
                'history': self.history, 'cursor': self.cursor,
                'generation': self.generation}

    @property
    def current(self):
        return self.history[self.cursor] if self.cursor >= 0 else None

    def queue_rows(self):
        """Actual history, forward history, then unplayed tracks in deck order."""
        for i, u in enumerate(self.history):
            yield (u, i, 'Played' if i < self.cursor else
                   'Bookmark' if i == self.cursor else 'Upcoming (history)')
        for u in self.order:
            if u not in self.heard:
                yield (u, -1, 'Upcoming')

    def _advance_head(self):
        while self.head < len(self.order) and self.order[self.head] in self.heard:
            self.head += 1

    def forward(self, available, repeat=False, stopped=False):
        if stopped and self.current and available(self.current):
            return ('resume', self.cursor, self.current)
        for i in range(self.cursor + 1, len(self.history)):
            if available(self.history[i]):
                return ('history', i, self.history[i])
        for i in range(self.head, len(self.order)):
            u = self.order[i]
            if u not in self.heard and available(u):
                return ('new', i, u)
        if repeat:
            if self.cycle is None:
                self.cycle = self.order.copy()
                random.shuffle(self.cycle)
                if len(self.cycle) > 1 and self.cycle[0] == self.current:
                    self.cycle[0], self.cycle[1] = self.cycle[1], self.cycle[0]
            for i, u in enumerate(self.cycle):
                if available(u):
                    return ('cycle', i, u)
        return None

    def previous(self, available):
        for i in range(self.cursor - 1, -1, -1):
            if available(self.history[i]):
                return ('history', i, self.history[i])
        return None

    def commit(self, actual, candidate=None):
        if actual not in self.members:
            raise ValueError('track outside deck')
        if candidate and candidate[2] == actual:
            kind, i, _ = candidate
            if kind in ('history', 'resume'):
                if 0 <= i < len(self.history) and self.history[i] == actual:
                    self.cursor = i
                    return
            if kind == 'cycle' and self.cycle is not None:
                self.order = self.cycle
                self.cycle = None
                self.history = []
                self.heard = set()
                self.cursor = -1
                self.head = 0
                self.generation = uuid.uuid4().hex
        if actual == self.current:
            return
        # A manual selection changes navigation, but never makes already heard
        # entries eligible for automatic selection again. Preserve forward
        # history (it still records songs already played).
        if self.cursor < len(self.history) - 1:
            # Keep prior heard tracks in history; jump to the end for a manual
            # selection rather than discarding the forward portion of history.
            self.cursor = len(self.history) - 1
        self.history.append(actual)
        self.cursor = len(self.history) - 1
        self.heard.add(actual)
        self.cycle = None
        self._advance_head()


def order_type():
    global _ORDER_TYPE
    if _ORDER_TYPE is not None:
        return _ORDER_TYPE
    if not hasattr(RB, 'PlayOrder'):
        raise RuntimeError('This Rhythmbox build does not expose RB.PlayOrder through GI')
    # Fail closed before touching native registrations if the installed typelib
    # does not support the necessary virtual methods.
    needed = ('get_next', 'go_next', 'has_next', 'get_previous', 'go_previous',
              'has_previous', 'playing_entry_removed', 'playing_source_changed',
              'query_model_changed')
    for name in needed:
        if not hasattr(RB.PlayOrder, 'do_' + name):
            raise RuntimeError('Rhythmbox GI cannot override PlayOrder.' + name)

    class TrackShuffleOrder(RB.PlayOrder):
        __gtype_name__ = 'RbPersistentTrackShuffleOrder'

        def _source(self):
            return self.get_source()

        def _candidate(self, previous=False):
            c = _CONTROLLER
            if c is None:
                return None
            return c.candidate(self._source(), previous)

        def _entry(self, previous=False):
            try:
                candidate = self._candidate(previous)
                return _CONTROLLER.lookup(candidate[2]) if candidate else None
            except Exception:
                LOG.exception('Play-order lookup failed')
                return None

        def do_get_next(self):
            return self._entry()

        def do_get_previous(self):
            return self._entry(True)

        def do_go_next(self):
            self._go(False)

        def do_go_previous(self):
            self._go(True)

        def _go(self, previous):
            try:
                candidate = self._candidate(previous)
                entry = _CONTROLLER.lookup(candidate[2]) if candidate else None
                if entry is not None:
                    _CONTROLLER.intent = (self._source(), candidate)
                    # Native queue handling expects its play-order current entry
                    # to move here. Persist only on actual playing-song-changed.
                    self.set_playing_entry(entry)
            except Exception:
                LOG.exception('Play-order navigation failed')

        def do_has_next(self):
            try:
                return bool(_CONTROLLER and _CONTROLLER.has_next(self._source()))
            except Exception:
                LOG.exception('Next availability check failed')
                return False

        def do_has_previous(self):
            try:
                return bool(self._candidate(True))
            except Exception:
                return False

        def do_playing_entry_removed(self, entry):
            # A browser row disappearing is not a request to stop or skip audio.
            # Actual database deletion is handled by URI lookup on advancement.
            pass

        def do_query_model_changed(self):
            if _CONTROLLER:
                _CONTROLLER.invalidate_preview(self._source())

        def do_playing_source_changed(self):
            if _CONTROLLER:
                _CONTROLLER.invalidate_preview(self._source())

    _ORDER_TYPE = TrackShuffleOrder
    return _ORDER_TYPE


class TrackShuffle(GObject.Object, Peas.Activatable):
    object = GObject.property(type=GObject.Object)

    def __init__(self):
        super().__init__()
        self.shell = self.player = self.db = self.app = self.settings = None
        self.deck = self.preview = self.intent = None
        self.preview_model = None
        self.position = 0
        self.last_position_save = None
        self.connections = []
        self.native_types = {}
        self.replaced = []
        self.original_action = self.action = None
        self.original_play_action = self.play_action = None
        self.armed_source = None
        self.timer = self.seek_timer = None
        self.dialog = None
        self.active = False
        self.pending_seek = None
        self.pending_start = None
        self.start_timer = None
        self.installing = False
        self.queue_page = self.queue_window = self.queue_view = None
        self.queue_action = None
        self.queue_menu = False
        self.last_source = None

    def mode(self):
        return self.settings.get_string('play-order') if self.settings else 'linear'

    def key(self, source):
        if source is None:
            return None
        if source == self.shell.props.library_source:
            return ('library', 'Music')
        try:
            if any(source == p for p in self.shell.props.playlist_manager.get_playlists()):
                name = source.props.name
                if name not in GROUP_MODES:
                    return ('playlist', name)
        except Exception:
            LOG.exception('Cannot identify playback source')
        return None

    def resolve(self, key):
        if key[0] == 'library':
            return self.shell.props.library_source
        return next((p for p in self.shell.props.playlist_manager.get_playlists()
                     if p.props.name == key[1]), None)

    def lookup(self, u):
        if not u or self.db is None:
            return None
        return self.db.entry_lookup_by_location(u)

    def snapshot(self, source):
        if self.key(source) is None:
            return []
        model = source.props.query_model
        if model is None:
            return []
        # Resolve each row from its index, rather than advancing a GtkTreeIter
        # through a mutable RhythmDBQueryModel. No iterator is retained across
        # calls or event-loop turns; the resulting deck contains only URIs.
        count = model.iter_n_children(None)
        tracks = []
        for index in range(count):
            tree_iter = model.get_iter(Gtk.TreePath.new_from_string(str(index)))
            entry = model.get_value(tree_iter, 0)
            location = uri(entry)
            if location:
                tracks.append(location)
        if source.props.query_model != model or model.iter_n_children(None) != count:
            raise RuntimeError('Track selection changed during snapshot; try again')
        return list(dict.fromkeys(tracks))

    def invalidate_preview(self, source=None):
        # Only the uncommitted candidate is invalidated. Never the saved deck.
        self.preview = self.preview_model = None

    def deck_for(self, source, build=True):
        key = self.key(source)
        if key is None:
            return None
        if self.deck is not None:
            return self.deck if self.deck.source == key else None
        if not build:
            return None
        model = source.props.query_model
        if self.preview is not None and self.preview.source == key and self.preview_model == model:
            return self.preview
        tracks = self.snapshot(source)
        if not tracks:
            return None
        self.preview = Deck.create(key, tracks)
        self.preview_model = model
        return self.preview

    def candidate(self, source, previous=False):
        d = self.deck_for(source, not previous)
        if d is None:
            return None
        if previous:
            return d.previous(self.lookup)
        stopped = self.player.get_playing_entry() is None
        return d.forward(self.lookup, self.mode() == MODES[1], stopped)

    def has_next(self, source):
        if self.key(source) is None:
            return False
        d = self.deck_for(source, False)
        if d is None:
            if self.deck is not None:
                return False
            model = source.props.query_model
            return bool(model is not None and model.iter_n_children(None))
        return d.head < len(d.order) or d.cursor < len(d.history) - 1 or self.mode() == MODES[1] or (self.player.get_playing_entry() is None and d.current is not None)

    def load(self):
        data = read_json(STATE / 'deck.json')
        if data is None:
            return
        try:
            self.deck = Deck.restore(data)
            pos = read_json(STATE / 'position.json') or {}
            if pos.get('generation') == self.deck.generation and pos.get('uri') == self.deck.current:
                self.position = max(0, int(pos.get('position', 0)))
        except (KeyError, ValueError, TypeError):
            self.deck = None
            LOG.exception('Invalid saved Track Shuffle state; preserving file')

    def save_deck(self):
        if self.deck is not None:
            try:
                write_json(STATE / 'deck.json', self.deck.serialize())
            except OSError:
                LOG.exception('Cannot save shuffle sequence')

    def save_position(self, force=False):
        if self.deck is None or self.deck.current is None:
            return
        value = (self.deck.generation, self.deck.current, self.position)
        if not force and value == self.last_position_save:
            return
        try:
            write_json(STATE / 'position.json', {'generation': value[0], 'uri': value[1], 'position': value[2]})
            self.last_position_save = value
        except OSError:
            LOG.exception('Cannot save shuffle bookmark')

    def in_queue(self):
        try:
            return bool(self.player.get_property('playing-from-queue'))
        except Exception:
            return False

    def playing_time(self):
        result = self.player.get_playing_time()
        if isinstance(result, tuple):
            return max(0, int(result[1])) if result[0] else None
        return max(0, int(result))

    def checkpoint(self):
        if self.mode() not in MODES or self.deck is None or self.in_queue() or self.pending_seek or self.pending_start:
            return
        try:
            entry = self.player.get_playing_entry()
            if self.key(self.player.get_playing_source()) == self.deck.source and uri(entry) == self.deck.current:
                current = self.playing_time()
                if current is not None:
                    self.position = current
                    self.save_position()
        except Exception:
            LOG.exception('Cannot checkpoint Track Shuffle')

    def tick(self):
        if not self.active:
            return GLib.SOURCE_REMOVE
        self.checkpoint()
        self.refresh_queue()
        return GLib.SOURCE_CONTINUE

    def elapsed(self, _player, seconds):
        # Cache departure time while the old song is still playing. Do not write
        # to disk every second. Album/Folder can switch play-order before EOS.
        if self.mode() not in MODES or self.deck is None or self.in_queue() or self.pending_seek or self.pending_start:
            return
        try:
            if self.key(self.player.get_playing_source()) == self.deck.source and uri(self.player.get_playing_entry()) == self.deck.current:
                self.position = max(0, int(seconds))
        except Exception:
            pass

    def changed_mode(self, *_args):
        if self.installing:
            return
        if self.mode() not in MODES:
            self.armed_source = None
            if self.pending_start:
                self.abort_start(False, notify=False)
            self.save_position(True)
            self.intent = None
            self.cancel_seek()
        self.sync_button()
        self.refresh_queue()

    def song_changed(self, _player, entry):
        if not self.active or self.installing or self.mode() not in MODES or self.in_queue():
            return
        if entry is None:
            if not self.pending_start:
                self.save_position(True)
            return
        try:
            source = self.player.get_playing_source()
            key, u = self.key(source), uri(entry)
            if self.pending_start:
                if (source != self.pending_start['source'] or u != self.pending_start['uri']):
                    return  # old stream/crossfade; wait for confirmed new stream
                self.confirm_start()
                return
            if not u:
                return
            if self.pending_seek and (source != self.pending_seek[0] or u != self.pending_seek[1]):
                return  # asynchronous resume: preserve the saved bookmark until confirmed
            # Session Restore may correct native first-Play selection. Do not
            # consume the transient wrong song during that correction.
            pending = read_json(PENDING) or {}
            if pending.get('pid') == os.getpid() and pending.get('uri') != u:
                return
            # A transition may emit a stale entry while the shell replaces its
            # play order. Only an actually active outside track can suspend.
            if uri(self.player.get_playing_entry()) != u:
                return
            self.armed_source = None
            intent = self.intent
            self.intent = None
            # A deliberate play outside the session suspends it, rather than
            # replacing its membership or consuming its saved bookmark.
            if self.deck is not None and (key != self.deck.source or u not in self.deck.members):
                self.save_position(True)
                self.settings.set_string('play-order', 'linear-loop' if self.mode() == MODES[1] else 'linear')
                return
            if key is None:
                return
            d = self.deck_for(source)
            if d is None or u not in d.members:
                d = Deck.create(key, self.snapshot(source), u)
                candidate = None
            else:
                candidate = intent[1] if intent and intent[0] == source else None
            old = d.current
            old_generation, old_cursor = d.generation, d.cursor
            d.commit(u, candidate)
            was_new = self.deck is not d or old != d.current or old_generation != d.generation or old_cursor != d.cursor
            self.deck = d
            self.invalidate_preview()
            if was_new:
                self.position = 0
                self.save_deck()
                self.save_position(True)
            self.refresh_queue()
        except Exception:
            LOG.exception('Cannot commit played track')

    def sync_button(self):
        if self.action is not None:
            self.action.set_state(GLib.Variant('b', self.mode() in MODES))

    def refresh_native_order(self, mode):
        # Force the shell player to instantiate the new registered type. Keep
        # both standard setting names so Repeat and other plugins still work.
        if mode in MODES:
            self.settings.set_string('play-order', 'linear-loop' if mode == MODES[1] else 'linear')
            self.settings.set_string('play-order', mode)

    def register_orders(self):
        typ = order_type()
        for name, (gname, _label) in NATIVE.items():
            native = GObject.type_from_name(gname)
            if not native or not GObject.type_is_a(native, RB.PlayOrder.__gtype__):
                raise RuntimeError('Cannot safely restore native play order ' + gname)
            self.native_types[name] = native
        for name in MODES:
            # Remove before adding: native registry stores its key in the old
            # value object; replacing in-place would risk a dangling C key.
            self.player.remove_play_order(name)
            self.replaced.append(name)
            self.player.add_play_order(name, 'Track Shuffle', typ.__gtype__, False)

    def restore_orders(self):
        for name in list(self.replaced):
            self.player.remove_play_order(name)
            self.player.add_play_order(name, NATIVE[name][1], self.native_types[name], False)
            self.replaced.remove(name)

    def connect(self, obj, signal, handler):
        self.connections.append((obj, obj.connect(signal, handler)))

    def do_activate(self):
        global _CONTROLLER
        if self.active:
            return
        try:
            self.shell = self.object
            self.player = self.shell.props.shell_player
            self.db = self.shell.props.db
            self.app = Gio.Application.get_default()
            self.settings = Gio.Settings.new('org.gnome.rhythmbox.player')
            self.original_action = self.app.lookup_action('play-shuffle')
            if self.original_action is None or self.original_action.get_state() is None:
                raise RuntimeError('Native Shuffle action not found')
            self.load()
            saved_mode = self.mode()
            self.installing = True
            _CONTROLLER = self
            self.register_orders()
            self.action = Gio.SimpleAction.new_stateful('play-shuffle', GLib.VariantType.new('b'), GLib.Variant('b', saved_mode in MODES))
            self.connect(self.action, 'activate', self.shuffle_activated)
            self.connect(self.action, 'change-state', self.shuffle_state_requested)
            # Same action name, same toolbar/keyboard/menu bindings; original
            # object retained for full restoration when disabled.
            self.app.remove_action('play-shuffle')
            self.app.add_action(self.action)
            self.install_play_action()
            self.connect(self.settings, 'changed::play-order', self.changed_mode)
            self.connect(self.player, 'playing-song-changed', self.song_changed)
            self.connect(self.player, 'elapsed-changed', self.elapsed)
            self.connect(self.player, 'playing-source-changed', lambda *_: self.refresh_queue())
            self.connect(self.player, 'notify::playing-from-queue', lambda *_: self.refresh_queue())
            self.connect(self.player, 'playing-changed', lambda *_: self.refresh_queue())
            self.active = True
            self.refresh_native_order(saved_mode)
            self.installing = False
            self.sync_button()
            self.timer = GLib.timeout_add_seconds(5, self.tick)
            if saved_mode in MODES and self.deck is None:
                entry = self.player.get_playing_entry()
                if entry is not None:
                    self.song_changed(self.player, entry)
            self.install_queue_ui()
            LOG.warning('Track Shuffle %s activated', VERSION)
        except Exception as e:
            LOG.exception('Track Shuffle activation failed; restoring native behavior')
            self.do_deactivate()
            self.message('Track Shuffle could not be enabled', str(e))

    def selection_source(self):
        selected = self.shell.props.selected_page
        if self.key(selected) is not None:
            self.last_source = selected
            return selected
        if (self.queue_page is not None and selected == self.queue_page) or self.queue_window is not None:
            if self.key(self.last_source) is not None:
                return self.last_source
        return None

    def selected_page_changed(self, *_args):
        selected = self.shell.props.selected_page
        if self.key(selected) is not None:
            self.last_source = selected
        elif selected != self.queue_page:
            self.last_source = None
        if self.queue_view and selected == self.queue_page:
            try:
                self.queue_view.refresh(scroll=True)
            except Exception:
                LOG.exception('Cannot open Track Shuffle queue page')

    def session_playing(self):
        return bool(self.deck and self.mode() in MODES and not self.in_queue()
                    and self.key(self.player.get_playing_source()) == self.deck.source
                    and uri(self.player.get_playing_entry()) == self.deck.current
                    and self.deck.current is not None)

    def refresh_queue(self):
        if self.queue_view is not None:
            try:
                if self.queue_window is not None or self.shell.props.selected_page == self.queue_page:
                    self.queue_view.refresh()
            except Exception:
                LOG.exception('Cannot update shuffle queue display')

    def install_queue_ui(self):
        global _PAGE_TYPE
        self.selection_source()
        try:
            # The shell inserts Music under the Library group in its tree
            # model, but does not populate Music's construct-only parent
            # property. Resolve the registered group directly.
            parent = RB.DisplayPageGroup.get_by_id('library')
            if parent is None:
                raise RuntimeError('Library display group unavailable')
            if _PAGE_TYPE is None:
                class TrackShufflePage(RB.DisplayPage):
                    __gtype_name__ = 'RbPersistentTrackShufflePage'
                    # RB.DisplayPage defaults: selectable, not removable.
                _PAGE_TYPE = TrackShufflePage
            page = GObject.new(_PAGE_TYPE, shell=self.shell,
                               name='View Shuffle Queue', plugin=self,
                               visibility=True)
            page.set_icon_name('media-playlist-shuffle-symbolic')
            page.set_orientation(Gtk.Orientation.VERTICAL)
            view = QueueView(self)
            page.pack_start(view.widget, True, True, 0)
            self.shell.append_display_page(page, parent)
            self.queue_page, self.queue_view = page, view
            page.show_all()
            LOG.warning('Track Shuffle queue sidebar page added')
        except Exception:
            LOG.exception('Cannot add queue sidebar page; using Tools menu fallback')
            if self.queue_view:
                self.queue_view.close()
            if self.queue_page:
                try:
                    self.queue_page.delete_thyself()
                except Exception:
                    LOG.debug('Partial page cleanup failed', exc_info=True)
            self.queue_page = self.queue_view = None
        try:
            self.connect(self.shell, 'notify::selected-page', self.selected_page_changed)
            self.queue_action = Gio.SimpleAction.new('track-shuffle-view-queue', None)
            self.connect(self.queue_action, 'activate', self.open_queue)
            self.app.add_action(self.queue_action)
            self.app.add_plugin_menu_item('tools', 'track-shuffle-view-queue',
                Gio.MenuItem.new('View Shuffle Queue', 'app.track-shuffle-view-queue'))
            self.queue_menu = True
        except Exception:
            LOG.exception('Cannot add Track Shuffle Tools menu item')

    def open_queue(self, *_args):
        if self.queue_page is not None:
            self.shell.props.display_page_tree.select(self.queue_page)
            return
        if self.queue_window is None:
            self.queue_window = Gtk.Window(title='Track Shuffle Queue', transient_for=self.shell.props.window)
            self.queue_window.set_default_size(900, 560)
            self.queue_view = QueueView(self)
            self.queue_window.add(self.queue_view.widget)
            self.queue_window.connect('destroy', self.queue_window_closed)
            self.queue_window.show_all()
        self.queue_view.refresh(scroll=True)
        self.queue_window.present()

    def queue_window_closed(self, *_args):
        if self.queue_view:
            self.queue_view.close()
        self.queue_view = self.queue_window = None

    def remove_queue_ui(self):
        if self.queue_view:
            self.queue_view.close()
        if self.queue_window:
            self.queue_window.destroy()
        if self.queue_page:
            try:
                self.queue_page.delete_thyself()
            except Exception:
                LOG.exception('Cannot remove Track Shuffle display page')
        self.queue_page = self.queue_view = self.queue_window = None
        if self.queue_menu:
            try:
                self.app.remove_plugin_menu_item('tools', 'track-shuffle-view-queue')
            except Exception:
                LOG.exception('Cannot remove Track Shuffle menu item')
        if self.queue_action is not None:
            self.app.remove_action('track-shuffle-view-queue')
        self.queue_action = None
        self.queue_menu = False
        self.last_source = None

    def confirm_replace(self, operation, source=None):
        if self.pending_start or self.pending_seek or self.dialog is not None:
            return
        if operation == 'new':
            source = self.selection_source()
        if operation == 'new' and source is None:
            self.message('No selection', 'Choose Music or a regular playlist before opening View Shuffle Queue.')
            return
        callback = lambda: self.start_new(source) if operation == 'new' else self.reshuffle()
        if not self.deck or len(self.deck.heard) == len(self.deck.order):
            callback()
            return
        dlg = Gtk.MessageDialog(transient_for=self.queue_window or self.shell.props.window,
                                modal=True, message_type=Gtk.MessageType.QUESTION,
                                buttons=Gtk.ButtonsType.NONE,
                                text='Replace unfinished Track Shuffle?')
        dlg.format_secondary_text(
            'Reshuffle randomizes the same tracks and clears history.' if operation == 'reshuffle'
            else 'New Shuffle uses the current filters of the last selected Music or regular playlist. The saved queue and history will be replaced.')
        dlg.add_button('Cancel', Gtk.ResponseType.CANCEL)
        dlg.add_button('New Shuffle' if operation == 'new' else 'Reshuffle', Gtk.ResponseType.ACCEPT)
        dlg.set_default_response(Gtk.ResponseType.CANCEL)
        self.dialog = dlg
        def respond(dialog, response):
            self.dialog = None
            dialog.destroy()
            if self.active and response == Gtk.ResponseType.ACCEPT:
                callback()
        dlg.connect('response', respond)
        dlg.show_all()

    def message(self, title, detail):
        try:
            dlg = Gtk.MessageDialog(transient_for=self.shell.props.window, modal=True,
                                    message_type=Gtk.MessageType.WARNING, buttons=Gtk.ButtonsType.OK,
                                    text=title)
            dlg.format_secondary_text(detail)
            dlg.connect('response', lambda d, _r: d.destroy())
            dlg.show_all()
        except Exception:
            LOG.warning('%s: %s', title, detail)

    def cancel_session_restore(self):
        action = self.app.lookup_action('session-restore-abandon-pending')
        if action is not None and action.get_enabled():
            action.activate(None)

    def install_play_action(self):
        # Native Play prioritizes selected browser rows over the play order
        # when no stream is open. Intercept only an explicitly armed shuffle;
        # all other Play/Pause requests retain the original native action.
        original = self.app.lookup_action('play')
        if original is None or original.get_state() is not None:
            raise RuntimeError('Native Play action not found')
        self.original_play_action = original
        self.play_action = Gio.SimpleAction.new('play', original.get_parameter_type())
        self.play_action.set_enabled(original.get_enabled())
        self.connect(self.play_action, 'activate', self.toolbar_play)
        self.app.remove_action('play')
        self.app.add_action(self.play_action)

    def restore_play_action(self):
        if self.original_play_action is None:
            return
        current = self.app.lookup_action('play')
        if current is None or current == self.play_action:
            if current is not None:
                self.original_play_action.set_enabled(current.get_enabled())
                self.app.remove_action('play')
            self.app.add_action(self.original_play_action)
        self.play_action = self.original_play_action = None

    def toolbar_play(self, _action, parameter):
        source = self.armed_source

        if (
            self.active
            and source is not None
            and self.mode() in MODES
            and self.player.get_playing_entry() is None
            and not self.in_queue()
        ):
            if self.pending_start or self.pending_seek:
                return

            try:
                if (
                    self.deck is not None
                    and self.deck.source == self.key(source)
                ):
                    self.start_deck(self.deck, source)
                else:
                    self.start_new(source)

            except Exception as e:
                LOG.exception('Cannot start toolbar shuffle')
                self.message(
                    'Unable to start Track Shuffle', str(e)
                )
            return

        if self.original_play_action is not None:
            self.original_play_action.set_enabled(
                self.play_action.get_enabled()
            )
            self.original_play_action.activate(parameter)

    def shuffle_activated(self, action, value):
        self.toggle(action, value)
        self.sync_button()

    def shuffle_state_requested(self, action, value):
        if value.get_boolean() != (self.mode() in MODES):
            self.toggle(action, value)
        self.sync_button()

    def toggle(self, _action, _parameter):
        """Suspend shuffle or choose how to enable it."""
        if not self.active:
            return
        if self.dialog is not None:
            self.dialog.present()
            return
        if self.pending_start or self.pending_seek:
            return

        if self.mode() in MODES:
            self.checkpoint()
            self.armed_source = None
            self.settings.set_string(
                'play-order',
                'linear-loop' if self.mode() == MODES[1]
                else 'linear'
            )
            self.sync_button()
            self.refresh_queue()
            return

        # Unlike the sidebar, the toolbar must never use a remembered Music
        # selection or the playing source while an unrelated queue is visible.
        selected = self.shell.props.selected_page
        source = None
        if self.key(selected) is not None or (
                self.queue_page is not None and selected == self.queue_page):
            source = self.selection_source()
        can_start = self.key(source) is not None and not self.in_queue()

        if self.deck is None:
            if can_start:
                self.start_toolbar_shuffle(source)
            else:
                self.message('No selection',
                             'There is no saved Track Shuffle to resume. '
                             'Choose Music or a regular playlist to start a new shuffle.'
                             if not self.in_queue() else
                             'Finish playback from the native Play Queue before starting a new Track Shuffle.')
            return

        self.choose_toolbar_shuffle(source, can_start)

    def choose_toolbar_shuffle(self, source, can_start):
        """Offer the saved bookmark independently of the selected page."""
        can_resume = bool(self.deck and self.deck.current)
        dlg = Gtk.MessageDialog(transient_for=self.shell.props.window,
                                modal=True, message_type=Gtk.MessageType.QUESTION,
                                buttons=Gtk.ButtonsType.NONE,
                                text='Track Shuffle')
        detail = ('Resume the saved shuffle at its bookmark, or start a new shuffle '
                  'using the current filters. Starting a new shuffle replaces the '
                  'saved queue and history.')
        if not can_start:
            detail += ('\n\nNew Shuffle is unavailable while playing from the native Play Queue.'
                       if self.in_queue() else
                       '\n\nSelect Music or a regular playlist to start a new shuffle.')
        if not can_resume:
            detail += '\n\nThe saved shuffle has no playback bookmark yet.'
        dlg.format_secondary_text(detail)
        dlg.add_button('Cancel', Gtk.ResponseType.CANCEL)
        dlg.add_button('Resume Existing Shuffle', Gtk.ResponseType.APPLY)
        dlg.add_button('Start New Shuffle', Gtk.ResponseType.ACCEPT)
        dlg.set_response_sensitive(Gtk.ResponseType.APPLY, can_resume)
        dlg.set_response_sensitive(Gtk.ResponseType.ACCEPT, can_start)
        dlg.set_default_response(Gtk.ResponseType.CANCEL)
        self.dialog = dlg

        def respond(dialog, response):
            self.dialog = None
            dialog.destroy()
            if not self.active or self.pending_start or self.pending_seek:
                return
            if response == Gtk.ResponseType.APPLY and can_resume:
                self.resume()
            elif response == Gtk.ResponseType.ACCEPT and can_start:
                self.start_toolbar_shuffle(source)

        dlg.connect('response', respond)
        dlg.show_all()

    def start_toolbar_shuffle(self, source):
        """Create a fresh shuffle using the current selection."""
        try:
            key = self.key(source)
            tracks = self.snapshot(source)

            if key is None or not tracks:
                self.message(
                    'No eligible tracks',
                    'Choose a non-empty Music or playlist selection.'
                )
                return

            if self.in_queue():
                self.message('Track Shuffle unavailable',
                             'Finish playback from the native Play Queue before starting a new Track Shuffle.')
                return

            if self.player.get_playing_entry() is not None:
                # An explicit New Shuffle uses the selected source, even when
                # playback currently belongs to a different source.
                new = Deck.create(key, tracks)
                self.start_deck(new, source)
                return

            self.cancel_session_restore()
            self.cancel_seek()

            self.deck = Deck.create(key, tracks)
            self.position = 0
            self.intent = None
            self.invalidate_preview()

            self.armed_source = source
            self.save_deck()

            self.shell.props.display_page_tree.select(source)
            self.player.set_selected_source(source)

            self.enable_mode()
            self.refresh_queue()

        except Exception as e:
            LOG.exception('Cannot create toolbar shuffle')
            self.message('Unable to enable Track Shuffle', str(e))

    def suspend(self):
        """Return to native sequential playback without losing the deck."""
        if not self.active or self.pending_start or self.pending_seek or self.dialog is not None:
            return
        if self.mode() in MODES:
            self.checkpoint()
            self.settings.set_string('play-order', 'linear-loop' if self.mode() == MODES[1] else 'linear')
            self.sync_button()
            self.refresh_queue()
            try:
                self.shell.props.display_page_tree.select(self.shell.props.library_source)
                if self.queue_window is not None:
                    self.queue_window.hide()
            except Exception:
                LOG.exception('Cannot return to Music after suspending Track Shuffle')

    def enable_mode(self):
        mode = self.mode()
        if mode not in MODES:
            self.settings.set_string('play-order', MODES[1] if mode == 'linear-loop' else MODES[0])
        self.sync_button()

    def start_new(self, source):
        try:
            tracks = self.snapshot(source)
            if not tracks:
                self.message('No eligible tracks', 'Select Music or a regular playlist and choose a non-empty selection first.')
                return
            current = self.player.get_playing_entry()
            retain = (not self.in_queue() and self.player.get_playing_source() == source and uri(current) in tracks)
            new = Deck.create(self.key(source), tracks, uri(current) if retain else None)
            self.start_deck(new, source, retain=retain)
        except Exception as e:
            LOG.exception('Cannot start new Track Shuffle')
            self.message('Unable to start Track Shuffle', str(e))

    def reshuffle(self):
        try:
            if self.deck is None or self.pending_start or self.pending_seek:
                return
            source = self.resolve(self.deck.source)
            if source is None or self.key(source) != self.deck.source:
                raise RuntimeError('Saved playback source unavailable')
            new = Deck.create(self.deck.source, self.deck.order)
            # Prefer a different first track when currently playing the same
            # URI, so a reshuffle starts a genuinely new stream if possible.
            current = uri(self.player.get_playing_entry())
            if len(new.order) > 1 and new.order[0] == current:
                new.order[0], new.order[1] = new.order[1], new.order[0]
            self.start_deck(new, source)
        except Exception as e:
            LOG.exception('Cannot reshuffle Track Shuffle')
            self.message('Unable to reshuffle', str(e))

    def start_deck(self, new, source, retain=False, target=None, candidate=None):
        if self.pending_start or self.pending_seek:
            return
        if self.key(source) != new.source:
            raise RuntimeError('Playback source changed')
        if retain:
            first = self.player.get_playing_entry()
        elif target is not None:
            first = self.lookup(target)
        else:
            first = next((entry for u in new.order if (entry := self.lookup(u)) is not None), None)
        if first is None:
            raise RuntimeError('Requested track is not available')
        self.checkpoint()
        self.armed_source = None
        previous, previous_pos, old_mode = self.deck, self.position, self.mode()
        self.cancel_session_restore()
        self.cancel_seek()
        self.deck, self.position, self.intent = new, 0, None
        self.invalidate_preview()
        if retain:
            # Install the deck before enabling its order; ignore transient
            # song notifications during the synchronous native order change.
            self.position = self.playing_time() or 0
            self.installing = True
            try:
                self.enable_mode()
            finally:
                self.installing = False
            self.save_deck()
            self.save_position(True)
            self.refresh_queue()
            return
        self.pending_start = {'old_deck': previous, 'old_position': previous_pos,
                              'old_mode': old_mode, 'source': source,
                              'uri': uri(first), 'candidate': candidate,
                              'deadline': time.monotonic() + 15}
        try:
            self.enable_mode()
            same_stream = (not self.in_queue() and self.player.get_playing_source() == source
                           and uri(self.player.get_playing_entry()) == uri(first))
            self.player.play_entry(first, source)
            if same_stream and self.pending_start is not None:
                # A one-track reshuffle or manual replay may not emit a new-song signal.
                if self.player.set_playing_time(0) is False:
                    raise RuntimeError('Could not restart the selected track')
            if self.pending_start is not None:
                self.start_timer = GLib.timeout_add(200, self.verify_start)
        except Exception:
            self.abort_start(True, notify=False)
            raise
        finally:
            self.refresh_queue()

    def play_queue_row(self, generation, u, history_index):
        try:
            d = self.deck
            if not d or d.generation != generation or self.pending_start or self.pending_seek:
                return
            if u not in d.members:
                return
            if history_index >= 0 and (history_index >= len(d.history) or d.history[history_index] != u):
                return
            if history_index == d.cursor and u == d.current:
                self.resume()
                return
            source = self.resolve(d.source)
            if source is None:
                raise RuntimeError('Saved playback source unavailable')
            candidate = ('history', history_index, u) if history_index >= 0 else None
            self.start_deck(Deck.restore(d.serialize()), source, target=u, candidate=candidate)
        except Exception as e:
            LOG.exception('Cannot play queue row')
            self.message('Unable to play selected track', str(e))

    def confirm_start(self):
        pending = self.pending_start
        if pending is None:
            return
        self.pending_start = None
        if self.start_timer is not None:
            GLib.source_remove(self.start_timer)
            self.start_timer = None
        self.deck.commit(pending['uri'], pending.get('candidate'))
        self.position = 0
        self.intent = None
        self.save_deck()
        self.save_position(True)
        self.refresh_queue()
        LOG.warning('Track Shuffle started: %s tracks', len(self.deck.order))

    def verify_start(self):
        pending = self.pending_start
        if pending is None:
            self.start_timer = None
            return GLib.SOURCE_REMOVE
        if self.mode() not in MODES:
            self.start_timer = None
            self.abort_start(False, notify=False)
            return GLib.SOURCE_REMOVE
        if (not self.in_queue() and self.player.get_playing_source() == pending['source']
                and uri(self.player.get_playing_entry()) == pending['uri']):
            self.start_timer = None
            self.confirm_start()
            return GLib.SOURCE_REMOVE
        if time.monotonic() >= pending['deadline']:
            self.start_timer = None
            self.abort_start(True)
            return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE

    def abort_start(self, restore_mode, notify=True):
        pending = self.pending_start
        if pending is None:
            return
        self.pending_start = None
        if self.start_timer is not None:
            GLib.source_remove(self.start_timer)
            self.start_timer = None
        self.deck, self.position = pending['old_deck'], pending['old_position']
        self.intent = None
        self.invalidate_preview()
        if restore_mode:
            self.settings.set_string('play-order', pending['old_mode'])
        self.refresh_queue()
        if notify:
            self.message('Track Shuffle did not start', 'The requested track did not become active. The previous shuffle sequence has been retained.')

    def cancel_seek(self):
        if self.seek_timer is not None:
            GLib.source_remove(self.seek_timer)
            self.seek_timer = None
        self.pending_seek = None

    def resume(self):
        try:
            if self.deck is None or not self.deck.current or self.pending_start or self.pending_seek:
                return
            if self.session_playing():
                self.armed_source = None
                state = self.player.get_playing()
                if not bool(state[-1] if isinstance(state, tuple) else state):
                    self.player.playpause()
                return  # already active; do not restart/seek the current stream
            source = self.resolve(self.deck.source)
            entry = self.lookup(self.deck.current)
            if source is None or entry is None:
                self.message('Saved Track Shuffle is not ready', 'The saved source or track is unavailable. Try Resume again after Rhythmbox finishes loading.')
                return
            if self.key(source) != self.deck.source:
                raise RuntimeError('Saved playback source changed')
            pos = self.position
            self.armed_source = None
            self.cancel_session_restore()
            self.cancel_seek()
            self.pending_seek = (source, self.deck.current, pos, time.monotonic() + 8)
            self.enable_mode()
            self.player.play_entry(entry, source)
            if self.pending_seek:
                self.seek_timer = GLib.timeout_add(150, self.finish_seek)
            self.refresh_queue()
        except Exception as e:
            self.cancel_seek()
            LOG.exception('Cannot resume Track Shuffle')
            self.message('Unable to resume Track Shuffle', str(e))

    def finish_seek(self):
        pending = self.pending_seek
        if pending is None:
            self.seek_timer = None
            return GLib.SOURCE_REMOVE
        source, u, pos, deadline = pending
        try:
            if self.mode() not in MODES or self.player.get_playing_source() != source or uri(self.player.get_playing_entry()) != u:
                raise RuntimeError('Playback moved before resume seek')
            if pos == 0 or self.player.set_playing_time(pos) is not False:
                observed = self.playing_time()
                if pos == 0 or (observed is not None and abs(observed - pos) <= 3):
                    self.pending_seek = self.seek_timer = None
                    return GLib.SOURCE_REMOVE
        except Exception:
            LOG.debug('Waiting for resume seek', exc_info=True)
        if time.monotonic() >= deadline:
            LOG.warning('Resume seek was not confirmed')
            self.pending_seek = self.seek_timer = None
            if not self.session_playing() and self.mode() in MODES:
                self.settings.set_string('play-order', 'linear-loop' if self.mode() == MODES[1] else 'linear')
            self.refresh_queue()
            return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE

    def do_deactivate(self):
        global _CONTROLLER
        if self.pending_start:
            self.abort_start(True, notify=False)
        self.checkpoint()
        self.save_position(True)
        self.active = False
        self.installing = True
        self.armed_source = None
        self.remove_queue_ui()
        if self.dialog is not None:
            self.dialog.destroy()
            self.dialog = None
        if self.timer is not None:
            GLib.source_remove(self.timer)
            self.timer = None
        self.cancel_seek()
        for obj, handler in reversed(self.connections):
            try:
                obj.disconnect(handler)
            except (TypeError, RuntimeError):
                pass
        self.connections.clear()
        try:
            self.restore_play_action()
            if self.original_action is not None and self.app is not None:
                current = self.app.lookup_action('play-shuffle')
                if current is None or current == self.action:
                    if current is not None:
                        self.app.remove_action('play-shuffle')
                    self.original_action.set_state(GLib.Variant('b', self.mode() in MODES))
                    self.app.add_action(self.original_action)
            if self.replaced:
                mode = self.mode()
                self.restore_orders()
                self.refresh_native_order(mode)
        except Exception:
            LOG.exception('Cannot fully restore native shuffle registrations')
        finally:
            if _CONTROLLER is self:
                _CONTROLLER = None
            self.action = self.original_action = None
            self.installing = False


def paint_playing_row(tree, cell, highlighted):
    """Playback marker independent of GTK's interactive row selection."""
    cell.set_property('weight', 700 if highlighted else 400)
    cell.set_property('cell-background-set', False)
    cell.set_property('foreground-set', False)
    if not highlighted:
        return
    style = tree.get_style_context()
    has_bg, bg = style.lookup_color('theme_selected_bg_color')
    has_fg, fg = style.lookup_color('theme_selected_fg_color')
    if has_bg and has_fg:
        cell.set_property('cell-background-rgba', bg)
        cell.set_property('foreground-rgba', fg)
    # Themes without these named colors still get a bold playback marker.


class QueueView:
    """Read-only GTK projection of the controller's URI deck, not an RB source."""
    def __init__(self, controller):
        self.c = controller
        self.widget = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.widget.set_border_width(12)
        self.heading = Gtk.Label(label='Track Shuffle Queue', xalign=0)
        self.heading.get_style_context().add_class('title')
        self.widget.pack_start(self.heading, False, False, 0)
        self.summary = Gtk.Label(xalign=0)
        self.summary.set_line_wrap(True)
        self.widget.pack_start(self.summary, False, False, 0)
        controls = Gtk.Box(spacing=6)
        self.widget.pack_start(controls, False, False, 0)
        self.resume_button = Gtk.Button(label='Resume Shuffle')
        self.reshuffle_button = Gtk.Button(label='Reshuffle')
        self.new_button = Gtk.Button(label='New Shuffle')
        self.suspend_button = Gtk.Button(label='Suspend Shuffle')
        self.resume_button.connect('clicked', lambda *_: self.c.resume())
        self.reshuffle_button.connect('clicked', lambda *_: self.c.confirm_replace('reshuffle'))
        self.new_button.connect('clicked', lambda *_: self.c.confirm_replace('new'))
        self.suspend_button.connect('clicked', lambda *_: self.c.suspend())
        self.suspend_button.set_tooltip_text('Return to normal sequential playback; keep the saved shuffle')
        self.reshuffle_button.set_tooltip_text('Shuffle the same saved tracks again; reset history')
        self.new_button.set_tooltip_text('Use the current filters of the last selected Music or ordinary playlist')
        for button in (self.resume_button, self.reshuffle_button, self.new_button, self.suspend_button):
            controls.pack_start(button, False, False, 0)
        self.hint = Gtk.Label(xalign=0)
        self.hint.set_line_wrap(True)
        self.widget.pack_start(self.hint, False, False, 0)
        # number, status, title, artist, album, URI, history index, generation
        self.model = Gtk.ListStore(int, str, str, str, str, str, int, str)
        self.tree = Gtk.TreeView(model=self.model)
        self.highlight = None
        self.tree.set_search_column(2)
        self.tree.set_enable_search(True)
        for i, label in enumerate(('#', 'Status', 'Title', 'Artist', 'Album')):
            renderer = Gtk.CellRendererText()
            col = Gtk.TreeViewColumn(label, renderer, text=i)
            col.set_cell_data_func(renderer, self.paint_cell)
            col.set_resizable(True)
            if i == 2:
                col.set_expand(True)
            self.tree.append_column(col)
        self.tree.connect('row-activated', self.activate_row)
        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scroller.add(self.tree)
        self.widget.pack_start(scroller, True, True, 0)
        self.signature = None
        self.rows = None
        self.fill_id = None
        self.fill_index = 0
        self.metadata = {}
        self.scroll_pending = False
        self.closed = False

    def close(self):
        self.closed = True
        self.stop_fill()

    def stop_fill(self):
        if self.fill_id is not None:
            GLib.source_remove(self.fill_id)
            self.fill_id = None
        self.rows = None

    def paint_cell(self, _column, cell, model, it, *_args):
        row = model[it]
        paint_playing_row(self.tree, cell, self.highlight == (row[7], row[6], row[5]))

    def update_highlight(self, deck, playing):
        target = (deck.generation, deck.cursor, deck.current) if playing and deck and deck.current else None
        if target != self.highlight:
            self.highlight = target
            self.tree.queue_draw()

    def activate_row(self, _tree, path, _column):
        if self.fill_id is not None:
            return  # no activation against a partially rebuilt projection
        row = self.model[path]
        self.c.play_queue_row(row[7], row[5], row[6])

    def track_metadata(self, u):
        if u not in self.metadata:
            entry = self.c.lookup(u)
            if entry is None:
                # Do not cache missing entries: they may arrive during startup.
                from urllib.parse import unquote, urlsplit
                return (unquote(urlsplit(u).path.rsplit('/', 1)[-1]) or u, '', '')
            self.metadata[u] = tuple(entry.get_string(prop) or '' for prop in
                                     (RB.RhythmDBPropType.TITLE, RB.RhythmDBPropType.ARTIST,
                                      RB.RhythmDBPropType.ALBUM))
        return self.metadata[u]

    def status(self, status):
        if status == 'Bookmark':
            return 'Current' if self.c.session_playing() else 'Resume here'
        return status

    def refresh(self, scroll=False):
        if self.closed:
            return
        d = self.c.deck
        busy = bool(self.c.pending_start or self.c.pending_seek)
        playing = self.c.session_playing()
        self.update_highlight(d, playing)
        source = self.c.selection_source()
        source_key = self.c.key(source)
        self.resume_button.set_sensitive(bool(d and d.current and not busy and not playing))
        self.suspend_button.set_sensitive(bool(self.c.mode() in MODES and not busy))
        self.reshuffle_button.set_sensitive(bool(d and not busy))
        self.new_button.set_sensitive(bool(source_key and not busy))
        self.hint.set_text(('New Shuffle uses current filters in: ' + source_key[1] if source_key else
                            'Select Music or an ordinary playlist before starting a new shuffle.') +
                           '  •  Double-click a row to play it in this session.')
        if d is None:
            self.summary.set_text('No saved shuffle session.')
            self.stop_fill()
            self.model.clear()
            self.signature = None
            return
        pos = self.c.position
        state = 'Starting…' if busy else 'Active' if playing else 'Suspended'
        self.summary.set_text(f'{d.source[1]}  •  {state}  •  {len(d.order):,} tracks  •  '
                              f'{len(d.heard):,} played  •  {len(d.order)-len(d.heard):,} remaining  •  '
                              f'Bookmark {pos//60}:{pos%60:02d}')
        sig = (d.generation, len(d.history), d.cursor, playing)
        if self.signature == sig:
            if scroll:
                self.scroll_pending = True
                if self.fill_id is None:
                    self.scroll_to_bookmark()
            return
        old = self.signature
        # Typical advancement preserves the displayed ordering: change only
        # the two affected rows, even with a 40,000-track library.
        if old and old[0] == sig[0] and self.fill_id is None:
            old_len, old_cursor = old[1], old[2]
            same_length = old_len == len(d.history)
            appended = (len(d.history) == old_len + 1 and old_len < len(self.model)
                        and self.model[old_len][5] == d.history[-1]
                        and self.model[old_len][6] == -1)
            if same_length or appended:
                if appended:
                    self.model[old_len][6] = old_len
                for i in range(max(0, min(old_cursor, d.cursor)), max(old_cursor, d.cursor) + 1):
                    if i < len(d.history):
                        self.model[i][1] = self.status('Played' if i < d.cursor else
                                                       'Bookmark' if i == d.cursor else 'Upcoming (history)')
                self.signature = sig
                if scroll:
                    self.scroll_pending = True
                    self.scroll_to_bookmark()
                return
        if not old or old[0] != sig[0]:
            self.metadata.clear()
        self.stop_fill()
        self.signature = sig
        self.model.clear()
        self.rows = iter(d.queue_rows())
        self.fill_index = 0
        self.scroll_pending = True
        self.fill_id = GLib.idle_add(self.fill_batch)

    def fill_batch(self):
        if self.closed or self.rows is None:
            self.fill_id = None
            return GLib.SOURCE_REMOVE
        try:
            for _ in range(250):
                u, index, status = next(self.rows)
                title, artist, album = self.track_metadata(u)
                self.fill_index += 1
                self.model.append((self.fill_index, self.status(status), title, artist, album,
                                   u, index, self.signature[0]))
        except StopIteration:
            self.fill_id = self.rows = None
            self.scroll_to_bookmark()
            return GLib.SOURCE_REMOVE
        except Exception:
            LOG.exception('Cannot populate Track Shuffle queue')
            self.fill_id = self.rows = None
            self.signature = None
            return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE

    def scroll_to_bookmark(self):
        if self.scroll_pending and self.c.deck and self.c.deck.cursor >= 0:
            path = Gtk.TreePath.new_from_string(str(self.c.deck.cursor))
            self.tree.scroll_to_cell(path, None, True, 0.25, 0)
        self.scroll_pending = False
