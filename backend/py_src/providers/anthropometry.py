"""
Anthropometric conversions: a person's outline in a photo -> body measurements.

Kept separate from the MediaPipe provider so this math is unit-testable
without loading a 190 MB ML model (every function here takes plain numbers and
a boolean mask), and so a different pose source can reuse it unchanged.

WHAT THIS IS AND ISN'T
----------------------
A frontal photo shows how WIDE the body is at each height. Tape measurements
go all the way AROUND. This module measures the width of the person's actual
outline (MediaPipe's segmentation mask) at the bust, waist and hip lines, and
converts those widths to circumferences the way real, measured women's do.

It replaces an estimator that never looked at the body at all. That one took
the distance between the shoulder JOINTS and between the hip JOINTS and scaled
them by fixed multipliers -- so it saw the skeleton, not the person. Two
people with the same frame got the same measurements however different their
bodies were; fuller figures always came out too small (a tester measuring
107/90/107 was told 82/66/92); and waist and hips both came from the one hip
breadth, so every photo produced the same waist-to-hip ratio, 0.717.

WHERE THE NUMBERS COME FROM
---------------------------
Two US Army surveys, both released for unlimited public use:
  - ANSUR, 1988: 2,208 women (Gordon et al., NATICK/TR-89/044)
  - ANSUR II, 2012: 1,986 women (Gordon et al., NATICK/TR-15/007)

A survey has tape measurements but no photos, so the photos were made: a 3D body
(Anny, NAVER, Apache 2.0; its shapes are CC0) was shaped to each woman's own
measurements, photographed by a virtual phone at ordinary distances, heights and
arm positions, and read by THIS module. The relationships below are robust
(Huber) fits between what this module read and what the tape said. Nothing is
fitted to a test photo, a customer or any other data set.

What remains approximate, stated plainly:

  - Depth is invisible head-on. The breadth-to-circumference ratio is the
    population's; a body much deeper or shallower than average for its width
    reads correspondingly low or high.
  - Scale comes from the customer's stated height, so shoes and hair count a
    little; in a cropped photo it comes from the body's proportions instead.
  - Clothing is measured as part of the outline, so loose garments read large.

That is why the customer's usual sizes are required alongside a photo: the size
chart anchors the estimate and the photo adjusts it within that size.
"""

import math

# --- ANSUR II female means (cm) ---------------------------------------------
_STATURE = 162.85
_ACROMIAL_HEIGHT = 133.51      # top of the shoulder
_CHEST_HEIGHT = 117.16         # bust point
_WAIST_HEIGHT = 98.01          # omphalion (navel)
_TROCHANTERION_HEIGHT = 84.54  # top of the femur, ~ MediaPipe's hip landmark
_BUTTOCK_HEIGHT = 83.37        # fullest point of the seat

# --- Vertical scale ------------------------------------------------------
#
# Converting pixels to centimetres needs a known real length: the customer's
# height. When the head and feet are both in the photo, that is simply the
# outline from top to bottom (see whole_body_scale).
#
# In a cropped photo it is read from two spans between joints instead, each a
# known share of stature. The shares are where MediaPipe PLACES the joints, not
# where an anatomist would: its shoulder sits below the acromion and its ankle,
# seen by a phone looking slightly down, above the malleolus. Taking the
# anatomical heights (0.301 and 0.781) made every centimetre ~10% too long, on
# real photos and virtual ones alike.
SHOULDER_TO_ANKLE_RATIO = 0.713
SHOULDER_TO_HIP_RATIO = 0.276

# The whole outline and the joints measure the same body, so the two scales
# agree to within this (one standard deviation over the virtual photos). A gap
# of more than four means the outline isn't head to foot: a raised arm, a hem
# hiding the feet, something held overhead.
SCALE_AGREEMENT_SD = 0.027
MAX_SCALE_DISAGREEMENT = 4 * SCALE_AGREEMENT_SD

# The two spans must agree. Their ratio is ~0.385 for real standing bodies; a
# photo with the feet cropped off still gets ankle landmarks -- MediaPipe
# extrapolates them -- and those land too high, pushing the ratio up and the
# scale (and every measurement) up with it. Measured on real photos: feet in
# frame 0.365-0.40; feet cropped or guessed 0.43-0.50. The tolerance is wide on
# purpose -- people's proportions genuinely differ -- and exists to catch the
# broken case, not to police anyone's build.
EXPECTED_TORSO_TO_SPAN = SHOULDER_TO_HIP_RATIO / SHOULDER_TO_ANKLE_RATIO
TORSO_TO_SPAN_TOLERANCE = 0.05

# The top of the head is ~12.65 cm above the ear (ANSUR II tragion-to-top-of-
# head), and the nose sits at about ear height. A photo cropped at the chest
# still gets a confident nose landmark from MediaPipe -- invented at the very
# top edge -- so a nose with less than half this much room above it means the
# head isn't really in the photo. Half, to allow for hair or a crown that is
# only just cut off.
HEAD_TOP_ABOVE_NOSE_CM = 12.65
MIN_HEAD_ROOM_SHARE = 0.5

# --- Where the tape lines sit ---------------------------------------------
#
# Heights on the torso are expressed as a fraction t of the way from the
# shoulder landmarks (t=0) to the hip landmarks (t=1), from the ANSUR heights.
def _t(height_cm):
    return (_ACROMIAL_HEIGHT - height_cm) / (_ACROMIAL_HEIGHT - _TROCHANTERION_HEIGHT)


BUST_LINE_T = _t(_CHEST_HEIGHT)      # 0.34
NAVEL_LINE_T = _t(_WAIST_HEIGHT)     # 0.72
SEAT_LINE_T = _t(_BUTTOCK_HEIGHT)    # 1.02

# A tailor measures the bust at its fullest, the waist at its narrowest and the
# hips at their fullest -- points defined by the body, not by a fixed height.
# So the waist is searched between the midpoints to the neighbouring tape lines,
# and the hips over the same span either side of the seat line. The bust is
# read close to its line: just above it the arms join the shoulders.
BUST_BAND = (BUST_LINE_T - 0.06, BUST_LINE_T + 0.06)
WAIST_BAND = ((BUST_LINE_T + NAVEL_LINE_T) / 2, (NAVEL_LINE_T + SEAT_LINE_T) / 2)
HIP_BAND = (WAIST_BAND[1], SEAT_LINE_T + (SEAT_LINE_T - WAIST_BAND[1]))

# Narrowest / fullest are read as low / high percentiles of the band rather than
# its extremes, so a single row where the mask frays doesn't decide the answer.
WAIST_PERCENTILE = 15
HIP_PERCENTILE = 85

# A band needs at least this share of its rows readable (see torso_width) for
# its figure to be used. Below it the arms cover that part of the body, and the
# field falls back to the customer's stated size.
MIN_MEASURABLE_ROW_SHARE = 0.25

# Typical half-widths of the arm (ANSUR II: flexed biceps and forearm
# circumferences taken as round, and hand breadth), for cutting an arm that
# rests against the body away from the torso.
UPPER_ARM_HALF_WIDTH_CM = 30.56 / math.pi / 2   # 4.9
FOREARM_HALF_WIDTH_CM = 26.41 / math.pi / 2     # 4.2
HAND_HALF_WIDTH_CM = 7.82 / 2                   # 3.9

# --- Widths -> circumferences ------------------------------------------------
#
# (constant, per cm of height, per cm of bust, waist and hip width). The widths
# are used together because they inform each other: arms join the body right at
# the bust line, so the bust is the width this module reads least cleanly.
_BUST_FROM_WIDTHS = (18.6358, 0.0403, 0.5789, 1.8812, 0.0675)
_HIPS_FROM_WIDTHS = (-6.9916, 0.1579, 0.0037, 0.8349, 1.6449)

# (constant, per cm of height, per cm of its own width), for a photo where the
# arms hide one of the others.
_BUST_FROM_OWN_WIDTH = (15.0982, 0.1686, 1.8323)
_HIPS_FROM_OWN_WIDTH = (-13.6312, 0.1834, 2.3326)


def pixels_to_cm_scale(shoulder_to_ankle_px: float, height_cm: float) -> float:
    """
    Centimetres per pixel from the shoulder-to-ankle span alone.

    Raises:
        ValueError: if the span is unusable (zero/negative), which means the
            landmarks were too degenerate to scale from.
    """
    if shoulder_to_ankle_px <= 0:
        raise ValueError("shoulder-to-ankle span must be positive")
    if height_cm <= 0:
        raise ValueError("height must be positive")
    return SHOULDER_TO_ANKLE_RATIO * height_cm / shoulder_to_ankle_px


def combined_scale(shoulder_to_ankle_px, shoulder_to_hip_px, height_cm,
                   ankles_in_frame=True):
    """
    Centimetres per pixel, and which spans it came from.

    Both spans are averaged when the feet are in the photo and the two agree.
    Otherwise -- feet cropped, so the ankle landmarks are extrapolated -- the
    shoulder-to-hip span is used alone. That is less precise, but refusing every
    photo cut off above the feet would refuse a large share of ordinary photos,
    and the estimate is anchored on the customer's stated sizes anyway.

    Returns:
        (cm_per_px, "both" | "torso")

    Raises:
        ValueError: if the torso span itself is unusable.
    """
    if shoulder_to_hip_px <= 0:
        raise ValueError("shoulder-to-hip span must be positive")
    if height_cm <= 0:
        raise ValueError("height must be positive")
    from_torso = SHOULDER_TO_HIP_RATIO * height_cm / shoulder_to_hip_px
    if ankles_in_frame and shoulder_to_ankle_px and shoulder_to_ankle_px > 0:
        ratio = shoulder_to_hip_px / shoulder_to_ankle_px
        if abs(ratio - EXPECTED_TORSO_TO_SPAN) <= TORSO_TO_SPAN_TOLERANCE:
            from_ankles = pixels_to_cm_scale(shoulder_to_ankle_px, height_cm)
            return (from_ankles + from_torso) / 2, "both"
    return from_torso, "torso"


def _body_rows(mask, nose_y, ankle_y):
    """
    First and last row of the person, followed outward from the nose and the
    ankles, so a stray speck elsewhere in the mask can't stretch the body.
    None if the mask is empty at either.
    """
    import numpy as np
    filled = np.asarray(mask).any(axis=1)
    last = len(filled) - 1
    top = min(max(int(nose_y), 0), last)
    bottom = min(max(int(ankle_y), 0), last)
    if not filled[top] or not filled[bottom]:
        return None
    while top > 0 and filled[top - 1]:
        top -= 1
    while bottom < last and filled[bottom + 1]:
        bottom += 1
    return top, bottom


def whole_body_scale(mask, nose_y, ankle_y, height_cm, joint_scale):
    """
    Centimetres per pixel from the outline's full height, head to feet -- or
    None when that isn't the customer's height: the outline touches the top or
    bottom edge (cropped), or it disagrees with the joints' scale.
    """
    rows = _body_rows(mask, nose_y, ankle_y)
    if rows is None or rows[0] == 0 or rows[1] == len(mask) - 1:
        return None
    scale = height_cm / (rows[1] - rows[0] + 1)
    if abs(joint_scale / scale - 1) > MAX_SCALE_DISAGREEMENT:
        return None
    return scale


def _torso_run(row, mid_x):
    """The unbroken stretch of body pixels containing mid_x, or None."""
    width = len(row)
    x = int(round(mid_x))
    if not (0 <= x < width) or not row[x]:
        return None
    left = x
    while left > 0 and row[left - 1]:
        left -= 1
    right = x
    while right < width - 1 and row[right + 1]:
        right += 1
    return left, right


def torso_width(row, mid_x, arms):
    """
    Width in pixels of the torso in one row of the mask, and how it was read --
    or (None, None) if this row can't be measured.

    The torso is the run of body pixels through the body's midline. Each arm
    crossing the row is one of three cases:
      - visibly separate (background between it and the torso): ignored;
      - resting beside the torso, so the two join in the mask: nothing in a
        mask says where the arm ends, so the torso is cut at the arm's inner
        edge, using a typical arm width. The row is still used -- arms by the
        sides are how most people stand -- but it is marked "estimated";
      - in front of the torso (its centre more than one arm-width inside the
        outline, e.g. hands on hips): the row is skipped.

    Args:
        row: one row of the person mask (sequence of bools)
        mid_x: x of the body's midline
        arms: [(centre_x, half_width_px), ...] for each arm segment in this row

    Returns:
        (width_px, "clear" | "estimated") or (None, None)
    """
    run = _torso_run(row, mid_x)
    if run is None:
        return None, None
    left, right = run
    quality = "clear"
    for arm_x, half in arms:
        x = int(round(arm_x))
        if x < left or x > right:
            low, high = (x, left) if x < left else (right, x)
            low, high = max(low, 0), min(high, len(row) - 1)
            if not all(row[low:high + 1]):
                continue                    # background between: separate
            # Joined at the edge: the arm's centre is just outside the torso
            # run's measured edge, which is really the arm's outer edge.
        if x <= mid_x:
            if x - left > 2 * half:
                return None, None           # in front of the torso
            left = max(left, int(round(arm_x + half)))
        else:
            if right - x > 2 * half:
                return None, None
            right = min(right, int(round(arm_x - half)))
        quality = "estimated"
        if right <= left:
            return None, None
    return right - left, quality


def _percentile(values, q):
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * q / 100
    low = math.floor(position)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def silhouette_breadths(mask, shoulder_y, hip_y, mid_x, arm_segments, cm_per_px):
    """
    Bust, waist and hip breadths (cm) measured from the person mask.

    Args:
        mask: 2D boolean array-like, True where the person is
        shoulder_y, hip_y: y of the shoulder and hip landmark midpoints (px)
        mid_x: x of the body's midline (px)
        arm_segments: [((x0, y0), (x1, y1), half_width_cm), ...] -- each arm's
            bones and hand, with the typical half-width of that part
        cm_per_px: scale

    Returns:
        {"bust": cm|None, "waist": cm|None, "hips": cm|None,
         "quality": {field: "clear"|"estimated"|None}}

        Rows where the arms are visibly clear of the body are used when there
        are enough of them; otherwise rows where an arm rests beside the body
        are included too. A breadth is None only when too few rows could be
        read at all -- the arms covered that part of the body.
    """
    height = len(mask)
    span = hip_y - shoulder_y

    def arms_at(y):
        found = []
        for (x0, y0), (x1, y1), half_cm in arm_segments:
            if y0 != y1 and min(y0, y1) <= y <= max(y0, y1):
                found.append((x0 + (x1 - x0) * (y - y0) / (y1 - y0), half_cm / cm_per_px))
        return found

    def band_rows(band):
        top = int(math.ceil(shoulder_y + span * band[0]))
        bottom = int(math.floor(shoulder_y + span * band[1]))
        rows = [y for y in range(top, bottom + 1) if 0 <= y < height]
        read = [torso_width(mask[y], mid_x, arms_at(y)) for y in rows]
        return len(rows), [w for w, q in read if q == "clear"], [w for w, q in read if q]

    result, quality = {}, {}
    for field, band, q in (("bust", BUST_BAND, 50), ("waist", WAIST_BAND, WAIST_PERCENTILE),
                           ("hips", HIP_BAND, HIP_PERCENTILE)):
        total, clear, usable = band_rows(band)
        minimum = max(1, MIN_MEASURABLE_ROW_SHARE * total)
        if len(clear) >= minimum:
            widths, quality[field] = clear, "clear"
        elif len(usable) >= minimum:
            widths, quality[field] = usable, "estimated"
        else:
            widths, quality[field] = None, None
        # Not rounded: the waist is read from the ratio of two of these, and
        # rounding them first would move it by a few millimetres.
        result[field] = _percentile(widths, q) * cm_per_px if widths else None
    result["quality"] = quality
    return result


def _linear(coefficients, values):
    return coefficients[0] + sum(c * v for c, v in zip(coefficients[1:], values))


def bust_and_hips_from_breadths(height_cm, breadths):
    """
    Bust and hip circumferences (cm) from the outline breadths (cm) and height.
    A field is None only if its own breadth couldn't be read.
    """
    bust, waist, hips = (breadths[f] for f in ("bust", "waist", "hips"))
    if None not in (bust, waist, hips):
        widths = (height_cm, bust, waist, hips)
        return {"bust": round(_linear(_BUST_FROM_WIDTHS, widths), 1),
                "hips": round(_linear(_HIPS_FROM_WIDTHS, widths), 1)}
    return {
        "bust": None if bust is None else round(_linear(_BUST_FROM_OWN_WIDTH, (height_cm, bust)), 1),
        "hips": None if hips is None else round(_linear(_HIPS_FROM_OWN_WIDTH, (height_cm, hips)), 1),
    }


# --- Waist from proportions --------------------------------------------------
#
# The NATURAL waist: the narrowest part, where the measurements form asks the
# customer to put the tape and what the official size chart's waist column is.
# (The 1988 survey taped it separately from the waist at the navel, which is
# ~7 cm larger. For the bust and hips of each size on the chart, its women's
# natural waists average within about 1 cm of the chart's waist.)
#
# What a front photo measures most reliably is PROPORTION: the waist's width
# relative to the hips' in the same photo, which no scale error can distort.
# Combined with the bust and hips the stated sizes pin down, it predicts the
# waist far better than any of them alone: on virtual photos of 2,085 women,
# each predicted from the others, 1.9 cm average error, against 3.6 cm for the
# chart's waist at the stated size.
#
# Loose clothing hides the waist and only ever pushes the ratio UP, so it is
# capped at the 99th percentile of the women measured -- a garment can't push
# the estimate past real proportions -- but not floored: a ratio below the range
# is a genuinely defined waist, and flooring it would throw that away.
WAIST_MODEL_INTERCEPT = -46.4465
WAIST_MODEL_PER_BUST_CM = 0.4941
WAIST_MODEL_PER_HIPS_CM = 0.4198
WAIST_MODEL_PER_WAIST_HIP_RATIO = 45.885
WAIST_HIP_RATIO_CAP = 0.872

# Same fit without the photo, for when the arms hide the waist (2.2 cm).
WAIST_PRIOR_INTERCEPT = -26.3696
WAIST_PRIOR_PER_BUST_CM = 0.8012
WAIST_PRIOR_PER_HIPS_CM = 0.2662


def waist_from_proportions(bust_cm, hips_cm, waist_breadth=None, hip_breadth=None):
    """
    Natural waist circumference (cm) from the bust and hips (cm) the stated sizes give,
    and the photo's waist and hip breadths when both were readable.

    Returns:
        (waist_cm, used_photo)
    """
    if waist_breadth and hip_breadth:
        ratio = min(waist_breadth / hip_breadth, WAIST_HIP_RATIO_CAP)
        return round(WAIST_MODEL_INTERCEPT
                     + WAIST_MODEL_PER_BUST_CM * bust_cm
                     + WAIST_MODEL_PER_HIPS_CM * hips_cm
                     + WAIST_MODEL_PER_WAIST_HIP_RATIO * ratio, 1), True
    return round(WAIST_PRIOR_INTERCEPT
                 + WAIST_PRIOR_PER_BUST_CM * bust_cm
                 + WAIST_PRIOR_PER_HIPS_CM * hips_cm, 1), False
