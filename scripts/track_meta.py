"""F1 23 trackId -> circuit outline + metadata, used by build_tracks.py.

geo:     id of the outline in f1-circuits.geojson (bacinger/f1-circuits, MIT)
corners: official corner count for the 2023 layout; the builder keeps the N most
         significant detected bends so numbers line up with the official turns
dir:     race direction, "cw" or "ccw" (None for figure-8 Suzuka)

Optional per-track fixes if a number lands on the wrong bend:
  skip=[i]          drop detected bend i (0-based, before renumbering)
  extra=[0.42]      force a corner at 42 % of the lap
  start_shift=0.03  move the start/finish point along the outline
  reverse=True      flip the direction
"""

TRACKS = {
    0: dict(geo="au-1953", name="Melbourne", corners=14, dir="cw"),
    1: dict(geo="fr-1969", name="Paul Ricard", corners=15, dir="cw"),
    2: dict(geo="cn-2004", name="Shanghai", corners=16, dir="cw"),
    3: dict(geo="bh-2002", name="Sakhir (Bahrain)", corners=15, dir="cw"),
    4: dict(geo="es-1991", name="Catalunya", corners=14, dir="cw"),
    5: dict(geo="mc-1929", name="Monaco", corners=19, dir="cw"),
    6: dict(geo="ca-1978", name="Montreal", corners=14, dir="cw"),
    7: dict(geo="gb-1948", name="Silverstone", corners=18, dir="cw"),
    8: dict(geo="de-1932", name="Hockenheim", corners=17, dir="cw"),
    9: dict(geo="hu-1986", name="Hungaroring", corners=14, dir="cw"),
    10: dict(geo="be-1925", name="Spa", corners=19, dir="cw"),
    11: dict(geo="it-1922", name="Monza", corners=11, dir="cw"),
    12: dict(geo="sg-2008", name="Singapore", corners=19, dir="ccw"),
    13: dict(geo="jp-1962", name="Suzuka", corners=18, dir=None),  # figure-8
    14: dict(geo="ae-2009", name="Abu Dhabi", corners=16, dir="ccw"),
    15: dict(geo="us-2012", name="Texas (COTA)", corners=20, dir="ccw"),
    16: dict(geo="br-1940", name="Brazil (Interlagos)", corners=15, dir="ccw"),
    17: dict(geo="at-1969", name="Austria", corners=10, dir="cw"),
    18: dict(geo="ru-2014", name="Sochi", corners=18, dir="cw"),
    19: dict(geo="mx-1962", name="Mexico", corners=17, dir="cw"),
    20: dict(geo="az-2016", name="Baku", corners=20, dir="ccw"),
    26: dict(geo="nl-1948", name="Zandvoort", corners=14, dir="cw"),
    27: dict(geo="it-1953", name="Imola", corners=19, dir="ccw"),
    28: dict(geo="pt-2008", name="Portimão", corners=15, dir="cw"),
    29: dict(geo="sa-2021", name="Jeddah", corners=27, dir="ccw"),
    30: dict(geo="us-2022", name="Miami", corners=19, dir="ccw"),
    31: dict(geo="us-2023", name="Las Vegas", corners=17, dir="ccw"),
    32: dict(geo="qa-2004", name="Losail (Qatar)", corners=16, dir="cw"),
}

# Short layouts reuse the full-circuit map for now.
ALIASES = {21: 3, 22: 7, 23: 15, 24: 13}
