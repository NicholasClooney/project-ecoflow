"""Stable status text, independent dots, and terminal update boundaries."""

import asyncio
import io
import re
import unittest

from ecoflow_ble.board import Terminal, present
from ecoflow_ble.board_view import BoardState, render_board

ANSI = re.compile(r'\033\[[0-9;?]*[A-Za-z]')
DOT = re.compile(r'\033\[38;2;[0-9;]+m●\033\[0m')


def live_state():
    state = BoardState()
    state.set_connection('connected')
    state.observe('soc_candidate', dict(value=80, authenticated=True), received_at=10)
    return state


def frame(state, now=10, *, color=True, recording=False, width=80):
    return render_board(state, now=now, width=width, color=color, recording=recording)


class StatusRendering(unittest.TestCase):
    def test_web_status_is_dim_above_both_shortcuts_and_wraps_inside_the_panel(self):
        state = live_state()
        url = 'Web: http://127.0.0.1:8473/'
        for debug in [False, True]:
            state.debug_visible = debug
            for width in [1, 12, 32, 80, 100]:
                for color in [False, True]:
                    with self.subTest(debug=debug, width=width, color=color):
                        text = render_board(state, now=10, width=width, color=color, status_line=url)
                        plain = ANSI.sub('', text)
                        suffix = url + 'r record · d ' + ('board' if debug else 'debug') + 'q / Esc quit · Ctrl-C exit'
                        self.assertTrue(''.join(plain.split()).endswith(''.join(suffix.split())))
                        self.assertTrue(all(len(line) <= width for line in plain.splitlines()))
                        if color:
                            # Both URL and shortcuts use the renderer's same dim span.
                            url_cells = Terminal.cells(render_board(state, now=10, width=100,
                                                       color=True, status_line=url).splitlines()[-3])
                            self.assertEqual(url_cells, [(character, '2') for character in url])
                        else:
                            self.assertNotIn('\033', text)

    def test_live_changes_only_green_dot_every_two_seconds_with_a_four_second_period(self):
        state = live_state()
        frames = [frame(state, instant) for instant in [10, 11.5, 12, 13.5, 14]]
        self.assertEqual(frames[0], frames[1])
        self.assertEqual(frames[2], frames[3])
        self.assertEqual(frames[0], frames[4])
        self.assertNotEqual(frames[0], frames[2])
        self.assertEqual(len({DOT.sub('●', item) for item in frames}), 1)
        self.assertIn('38;2;45;145;75m●', frames[0])
        self.assertIn('38;2;45;100;75m●', frames[2])
        self.assertNotIn('sample', frames[0])
        self.assertEqual(state.snapshot(now=11)['sample_age_seconds'], 1.0)

    def test_custom_live_step_changes_only_live_and_not_rec_timing(self):
        state = live_state()
        standard = frame(state, recording=True)
        state.live_step_seconds = 0.5
        custom = frame(state, recording=True)
        self.assertEqual(DOT.sub('●', standard), DOT.sub('●', custom))
        red = r'\033\[38;2;\d+;50;50m●'
        self.assertEqual(re.findall(red, standard), re.findall(red, custom))
        self.assertNotEqual(frame(state), frame(state, 10.5))

    def test_rec_red_dot_is_independent_of_live_and_off_is_static_gray(self):
        state = live_state()
        before, after = frame(state, recording=True), frame(state, 10.5, recording=True)
        self.assertNotEqual(before, after)
        self.assertEqual(DOT.sub('●', before), DOT.sub('●', after))
        self.assertIn('REC on', before)
        self.assertIn('38;2;100;50;50m●', before)
        self.assertIn('38;5;244m●', frame(state))
        state.set_connection('disconnected')
        self.assertNotEqual(frame(state, recording=True), frame(state, 10.5, recording=True))
        self.assertEqual(frame(state), frame(state, 10.5))
        self.assertNotIn('Live', frame(state, recording=True))

    def test_stale_waiting_and_disconnected_do_not_animate_and_plain_live_is_stable(self):
        state = live_state()
        self.assertEqual(frame(state, 16), frame(state, 16.5))
        self.assertIn('Stale · 6s', frame(state, 16))
        self.assertIn('Disconnected', frame(BoardState()))
        waiting = BoardState()
        waiting.set_connection('connected')
        self.assertEqual(frame(waiting), frame(waiting, 11))
        self.assertIn('Waiting', frame(waiting))
        for recording in [False, True]:
            plain = frame(state, color=False, recording=recording)
            self.assertNotIn('\033', plain)
            self.assertEqual(plain, frame(state, 11, color=False, recording=recording))

    def test_exit_help_is_the_last_group_in_wide_and_narrow_frames(self):
        for width in [80, 32, 12]:
            text = frame(live_state(), color=False, width=width)
            lines = text.splitlines()
            footer = next(index for index, line in enumerate(lines) if line.startswith('q /'))
            self.assertIn('REC off', '\n'.join(lines[:footer]))
            self.assertNotIn('REC', '\n'.join(lines[footer:]))
            self.assertEqual(' '.join(lines[footer:]), 'q / Esc quit · Ctrl-C exit')
            self.assertTrue(all(len(line) <= width for line in lines))

    def test_terminal_updates_only_a_changed_dot_and_deduplicates_unchanged_frames(self):
        output = io.StringIO()
        output.isatty = lambda: True
        terminal = Terminal(output, environment={}, terminal_width=lambda: 80)
        state = live_state()
        terminal.draw(frame(state))
        start = len(output.getvalue())
        terminal.draw(frame(state, 10.5))
        self.assertEqual(len(output.getvalue()), start)
        terminal.draw(frame(state, 12))
        delta = output.getvalue()[start:]
        self.assertEqual(ANSI.sub('', delta).replace('\r', ''), '●')
        self.assertNotIn('Live', delta)
        self.assertNotIn('\033[2J', output.getvalue())
        terminal.restore()

    def test_no_color_tty_has_only_positioning_and_redirected_output_has_no_ansi(self):
        for tty in [False, True]:
            output = io.StringIO()
            output.isatty = lambda: tty
            terminal = Terminal(output, environment={'NO_COLOR': ''})
            state = live_state()
            terminal.draw(frame(state, color=terminal.color))
            first = output.getvalue()
            terminal.draw(frame(state, 11, color=terminal.color))
            self.assertEqual(output.getvalue(), first)
            terminal.restore()
            self.assertNotRegex(output.getvalue(), r'\033\[[0-9;]*m')
            if not tty:
                self.assertEqual(output.getvalue(), first)
                self.assertNotIn('\033', output.getvalue())

    def test_debug_toggle_reuses_the_terminal_block_and_clears_old_rows(self):
        from types import SimpleNamespace
        for no_color in (False, True):
            output = io.StringIO()
            output.isatty = lambda: True
            terminal = Terminal(output, environment={'NO_COLOR': ''} if no_color else {},
                                terminal_width=lambda: 80)
            state = live_state()
            state.diagnostics = SimpleNamespace(snapshot=lambda *, now: {
                'received': 20, 'rate_hz': 1.0, 'parse_failures': 0,
                'unknown_routes': [], 'unknown_fields': [],
            })
            normal = frame(state, color=terminal.color)
            terminal.draw(normal)
            state.debug_visible = True
            debug = frame(state, color=terminal.color)
            terminal.draw(debug)
            self.assertEqual(terminal.previous, debug.splitlines())
            before = len(output.getvalue())
            terminal.draw(debug)
            self.assertEqual(len(output.getvalue()), before)
            state.debug_visible = False
            terminal.draw(frame(state, color=terminal.color))
            self.assertEqual(terminal.previous, normal.splitlines())
            self.assertNotIn('\033[2J', output.getvalue())
            self.assertNotIn('\033[?1049', output.getvalue())
            self.assertEqual(output.getvalue().count('EcoFlow RAPID Pro'), 1)
            if no_color:
                self.assertNotRegex(output.getvalue(), r'\033\[[0-9;]*m')
            terminal.restore()

    def test_bold_title_and_independent_thin_rule_fit_even_narrow_frames(self):
        for width in [1, 12, 80]:
            colored = frame(live_state(), width=width)
            plain = frame(live_state(), width=width, color=False)
            self.assertIn('─' * min(width, 24), plain)
            self.assertLess(plain.index('─'), plain.index('B'))
            self.assertIn('\033[1m', colored)
            self.assertTrue(all(len(line) <= width for line in plain.splitlines()))


class RecordingFailure(unittest.IsolatedAsyncioTestCase):
    async def test_record_write_failure_makes_the_final_frame_rec_off(self):
        drawn = asyncio.Event()
        recording_states, records = [], []
        def render(*args, **kwargs):
            recording_states.append(kwargs['recording'])
            drawn.set()
            return render_board(*args, **kwargs)
        def record(event, **data):
            if records:
                raise OSError('synthetic storage failure')
            records.append(data)
        async def operation(emit):
            emit('protocol_stage', status='owned_account_authenticated')
            emit('soc_candidate', value=80, authenticated=True)
            await drawn.wait()
            emit('soc_candidate', value=79, authenticated=True)
        with self.assertRaises(OSError):
            await present(operation, state=BoardState(), render=render,
                          terminal=Terminal(io.StringIO(), environment={}), recording=True, record=record)
        self.assertEqual(recording_states, [True, False])
