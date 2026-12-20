import numpy as np
import pandas as pd

from engine.track import flight_track


class Ctx:
    def __init__(self, gps, armed):
        self._gps, self.armed = gps, armed

    def table(self, name):
        return self._gps if name == "GPS" else None


def gps(n=3000, **cols):
    t = np.arange(n) * 0.2
    df = pd.DataFrame({"t": t, "I": 0.0, "Status": 3.0, "Lat": 12.97 + t * 1e-6, "Lng": 77.59 + t * 1e-6})
    for k, v in cols.items():
        df[k] = v
    return df


def test_track_is_armed_only_thinned_and_rounded():
    tr = flight_track(Ctx(gps(), [(100.0, 500.0)]))
    assert tr["t"][0] >= 100 and tr["t"][-1] <= 500 and len(tr["t"]) <= 1000
    assert all(len(str(v).split(".")[1]) <= 6 for v in tr["lat"])


def test_glitches_and_no_fix_are_dropped():
    df = gps(200)
    df.loc[50, ["Lat", "Lng"]] = [0.0, 0.0]          # null island
    df.loc[60, "Lat"] = 13.5                          # ~60 km jump
    df.loc[70:79, "Status"] = 1.0                     # no fix
    tr = flight_track(Ctx(df, [(0.0, 40.0)]))
    assert 13.5 not in tr["lat"] and 0.0 not in tr["lat"] and len(tr["t"]) == 200 - 12


def test_no_gps_means_no_map():
    assert flight_track(Ctx(None, [(0.0, 10.0)])) is None
    assert flight_track(Ctx(gps(50, Status=1.0), [(0.0, 10.0)])) is None
