"""Component entry point: registers the engine with IBus and serves the
unix-socket endpoint used by the voice daemon to inject recognized text.

Run with --ibus when launched by ibus-daemon (normal operation); without
arguments it registers the component directly for debugging.
"""

import os
import sys
import time

import gi
gi.require_version('IBus', '1.0')
from gi.repository import GLib, GObject, IBus

from .engine import WbpinyinEngine, get_dicts, get_user_data
from .ipc import ENGINE_SOCK, UnixLineServer

COMPONENT_NAME = 'com.github.dusthunter.wbpinyin'
ENGINE_NAME = 'wbpinyin'


class IMApp:
    def __init__(self, exec_by_ibus):
        self.component = IBus.Component.new(
            COMPONENT_NAME, 'Wubi Pinyin Component', '0.1.0',
            'GPL-3.0-or-later', 'dusthunter',
            'https://github.com/dusthunter/wbpinyin',
            '/usr/bin/true', 'wbpinyin')
        desc = IBus.EngineDesc.new(
            ENGINE_NAME, '五笔拼音', 'zh',
            '五笔86与拼音混输输入法', 'GPL-3.0-or-later',
            'dusthunter', '', 'us')
        try:
            desc.symbol = '五'
        except Exception:  # noqa: BLE001
            pass
        self.component.add_engine(desc)

        self.mainloop = GLib.MainLoop()
        self.bus = IBus.Bus()
        self.bus.connect('disconnected', self._bus_disconnected_cb)
        self.factory = IBus.Factory.new(self.bus.get_connection())
        self.factory.add_engine(ENGINE_NAME, GObject.type_from_name('WbpinyinEngine'))

        # preload dictionaries and user data so the first activation is
        # instant (and an unreadable freq file is logged early)
        get_dicts()
        get_user_data()

        # voice text injection endpoint
        self.ipc = UnixLineServer(ENGINE_SOCK, self._on_ipc)
        self.ipc.start()

        if exec_by_ibus:
            self.bus.request_name(COMPONENT_NAME, 0)
        else:
            self.bus.register_component(self.component)
            self.bus.set_global_engine_async(ENGINE_NAME, -1, None, None, None)

    def run(self):
        self.mainloop.run()

    def _bus_disconnected_cb(self, bus):
        self.mainloop.quit()

    def _on_ipc(self, sock, obj):
        cmd = obj.get('cmd')
        if cmd == 'insert':
            text = obj.get('text', '')
            ok = False
            engine = WbpinyinEngine.current
            from . import engine as _eng
            _eng._STATS['insert'] += 1
            if engine is not None and text:
                try:
                    engine.clear_voice_preview()
                    engine.commit_text(IBus.Text.new_from_string(text))
                    ok = True
                    _eng._STATS['insert_ok'] += 1
                except Exception as e:  # noqa: BLE001
                    _log(f'InsertText failed: {e}')
            else:
                _eng._STATS['insert_no_current'] += 1
            _log(f'IPC insert: current_set={engine is not None} '
                 f'text={text[:20]!r} ok={ok}')
            return {'ok': ok}
        if cmd == 'preview':
            text = obj.get('text', '')
            engine = WbpinyinEngine.current
            _log(f'IPC preview: current_set={engine is not None} '
                 f'text={text[:20]!r}')
            if engine is not None:
                engine.show_voice_preview(text)
                return {'ok': True}
            return {'ok': False}
        if cmd == 'state':
            from . import engine as _eng
            return {
                'current_set': WbpinyinEngine.current is not None,
                'stats': dict(_eng._STATS),
            }
        return {'ok': False, 'error': f'unknown command: {cmd}'}


_LOG_FILE = os.path.expanduser('~/.cache/wbpinyin/engine.log')


def _log(msg):
    print(f'[wbpinyin] {msg}', file=sys.stderr, flush=True)
    # engine stderr is not captured by journald; mirror to the same log
    # file engine.py uses so IPC activity is diagnosable after the fact
    try:
        os.makedirs(os.path.dirname(_LOG_FILE), exist_ok=True)
        with open(_LOG_FILE, 'a', encoding='utf-8') as f:
            f.write(f'{time.strftime("%H:%M:%S")} {msg}\n')
    except OSError:
        pass


def main():
    try:
        import locale
        locale.setlocale(locale.LC_ALL, '')
    except Exception:  # noqa: BLE001
        pass
    IBus.init()
    IMApp('--ibus' in sys.argv[1:]).run()


if __name__ == '__main__':
    main()