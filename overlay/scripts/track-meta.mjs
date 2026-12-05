// F1 23 UDP trackId -> circuit outline (bacinger/f1-circuits id) + metadata.
// `corners` is the official corner count for the 2023 layout; the build script
// keeps the N most significant detected bends so numbering lines up with the
// official turn numbers as closely as possible.
// `dir` is the race direction: 'cw' (clockwise) or 'ccw'.
// `skip` lists detected-bend indices (0-based, after selection) to drop and
// `extra` lets you force a corner at a fraction of the lap (0..1) if detection
// misses one. Tweak these per track if a number lands in the wrong place.
export const TRACKS = {
  0:  { geo: 'au-1953', name: 'Melbourne',         corners: 14, dir: 'cw'  },
  1:  { geo: 'fr-1969', name: 'Paul Ricard',       corners: 15, dir: 'cw'  },
  2:  { geo: 'cn-2004', name: 'Shanghai',          corners: 16, dir: 'cw'  },
  3:  { geo: 'bh-2002', name: 'Sakhir (Bahrain)',  corners: 15, dir: 'cw'  },
  4:  { geo: 'es-1991', name: 'Catalunya',         corners: 14, dir: 'cw'  },
  5:  { geo: 'mc-1929', name: 'Monaco',            corners: 19, dir: 'cw'  },
  6:  { geo: 'ca-1978', name: 'Montreal',          corners: 14, dir: 'cw'  },
  7:  { geo: 'gb-1948', name: 'Silverstone',       corners: 18, dir: 'cw'  },
  8:  { geo: 'de-1932', name: 'Hockenheim',        corners: 17, dir: 'cw'  },
  9:  { geo: 'hu-1986', name: 'Hungaroring',       corners: 14, dir: 'cw'  },
  10: { geo: 'be-1925', name: 'Spa',               corners: 19, dir: 'cw'  },
  11: { geo: 'it-1922', name: 'Monza',             corners: 11, dir: 'cw'  },
  12: { geo: 'sg-2008', name: 'Singapore',         corners: 19, dir: 'ccw' },
  13: { geo: 'jp-1962', name: 'Suzuka',            corners: 18, dir: null  }, // figure-8
  14: { geo: 'ae-2009', name: 'Abu Dhabi',         corners: 16, dir: 'ccw' },
  15: { geo: 'us-2012', name: 'Texas (COTA)',      corners: 20, dir: 'ccw' },
  16: { geo: 'br-1940', name: 'Brazil (Interlagos)', corners: 15, dir: 'ccw' },
  17: { geo: 'at-1969', name: 'Austria',           corners: 10, dir: 'cw'  },
  18: { geo: 'ru-2014', name: 'Sochi',             corners: 18, dir: 'cw'  },
  19: { geo: 'mx-1962', name: 'Mexico',            corners: 17, dir: 'cw'  },
  20: { geo: 'az-2016', name: 'Baku',              corners: 20, dir: 'ccw' },
  26: { geo: 'nl-1948', name: 'Zandvoort',         corners: 14, dir: 'cw'  },
  27: { geo: 'it-1953', name: 'Imola',             corners: 19, dir: 'ccw' },
  28: { geo: 'pt-2008', name: 'Portimão',          corners: 15, dir: 'cw'  },
  29: { geo: 'sa-2021', name: 'Jeddah',            corners: 27, dir: 'ccw' },
  30: { geo: 'us-2022', name: 'Miami',             corners: 19, dir: 'ccw' },
  31: { geo: 'us-2023', name: 'Las Vegas',         corners: 17, dir: 'ccw' },
  32: { geo: 'qa-2004', name: 'Losail (Qatar)',    corners: 16, dir: 'cw'  },
};

// Short layouts reuse the full-circuit map for now.
export const ALIASES = { 21: 3, 22: 7, 23: 15, 24: 13 };
