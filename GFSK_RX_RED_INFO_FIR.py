#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Run the original red receiver with a sharper information-channel FIR."""

from gnuradio.fft import window
from gnuradio.filter import firdes

import GFSK_RX_RED as original
from dashboard.flowgraph import main as monitored_main


class GFSK_RX_RED_INFO_FIR(original.GFSK_RX_RED):
    def __init__(self):
        super().__init__()
        self._set_info_fir()

    def set_samp_rate(self, samp_rate):
        super().set_samp_rate(samp_rate)
        self._set_info_fir()

    def _set_info_fir(self):
        taps = firdes.low_pass_2(
            1.0, self.samp_rate * 2, 250_000, 35_000, 95, window.WIN_KAISER, 9.0
        )
        self.freq_xlating_fir_filter_xxx_0_0_0_2.set_taps(taps)


if __name__ == "__main__":
    raise SystemExit(monitored_main(["red"], module=original, graph_type=GFSK_RX_RED_INFO_FIR))
