"""How the detailed review filters, sorts and names photos and groups. Pure logic."""
from app.core.models import DupType


# Filter constants
FACE_FILTER_ALL = "All Photos"
FACE_FILTER_CLOSE = "Faces (Close-up)"
FACE_FILTER_FAR = "Faces (Distant)"
FACE_FILTER_ANY_FACES = "Has Any Faces"
FACE_FILTER_NO_FACES = "No Faces"
FACE_FILTER_GROUP = "Group Shots (3+)"

EVENT_FILTER_ALL = "All Events"

QUALITY_FILTER_ALL = "All Quality"
QUALITY_FILTER_LOW = "Low Quality"

# Expression filter (O5): isolate people photos by what makes them good/bad.
# All predicates require at least one detected face.
EXPR_FILTER_ALL = "All Expressions"
EXPR_FILTER_SMILING = "Smiling"
EXPR_FILTER_EYES_OPEN = "Eyes open"
EXPR_FILTER_BLINKING = "Blinking / eyes shut"
EXPR_FILTER_LOOKING_AWAY = "Looking away"
EXPR_FILTER_OPTIONS = [
    EXPR_FILTER_ALL, EXPR_FILTER_SMILING, EXPR_FILTER_EYES_OPEN,
    EXPR_FILTER_BLINKING, EXPR_FILTER_LOOKING_AWAY,
]
# Heuristic thresholds on the stored [0,1] per-face signals.
EXPR_SMILE_MIN = 0.5      # smiling if smile_score >= this
EXPR_EYES_OPEN_MIN = 0.6  # eyes clearly open at/above this
EXPR_EYES_SHUT_MAX = 0.5  # blinking/eyes-shut below this
EXPR_FRONTAL_MIN = 0.4    # looking away when head_pose_frontal below this

# Duplicate-type filter (O4): isolate exact byte-identical vs near-duplicate
# vs unique photos. (Multi-photo groups are already isolated by the "Hide
# single photos" checkbox; this splits them by kind.)
DUP_FILTER_ALL = "All"
DUP_FILTER_EXACT = "Exact duplicates"
DUP_FILTER_NEAR = "Near duplicates"
DUP_FILTER_UNIQUE = "Not duplicates"
DUP_FILTER_OPTIONS = [
    DUP_FILTER_ALL, DUP_FILTER_EXACT, DUP_FILTER_NEAR, DUP_FILTER_UNIQUE,
]


def photo_matches_dup(photo, dup_filter: str) -> bool:
    if dup_filter == DUP_FILTER_ALL:
        return True
    if dup_filter == DUP_FILTER_EXACT:
        return photo.dup_type == DupType.EXACT
    if dup_filter == DUP_FILTER_NEAR:
        return photo.dup_type == DupType.NEAR
    if dup_filter == DUP_FILTER_UNIQUE:
        return photo.dup_type == DupType.NONE
    return True


def photo_matches_expression(photo, expr_filter: str) -> bool:
    """True if a photo matches an expression filter. Only photos with a face
    can match a people-expression predicate (a landscape never 'smiles')."""
    if expr_filter == EXPR_FILTER_ALL:
        return True
    if photo.face_count <= 0:
        return False
    if expr_filter == EXPR_FILTER_SMILING:
        return (photo.smile_score or 0.0) >= EXPR_SMILE_MIN
    if expr_filter == EXPR_FILTER_EYES_OPEN:
        return (photo.eyes_open_score or 0.0) >= EXPR_EYES_OPEN_MIN
    if expr_filter == EXPR_FILTER_BLINKING:
        return (photo.eyes_open_score or 0.0) < EXPR_EYES_SHUT_MAX
    if expr_filter == EXPR_FILTER_LOOKING_AWAY:
        return (photo.head_pose_frontal or 0.0) < EXPR_FRONTAL_MIN
    return True

# Sort options for the photo grid (FEAT-05). Each maps to a (key, reverse) pair.
SORT_BEST = "Best first"
SORT_NEWEST = "Newest first"
SORT_OLDEST = "Oldest first"
SORT_LARGEST = "Largest first"
SORT_SMALLEST = "Smallest first"
# People-photo likability sorts (O5): order by the trait that makes a shot of
# people good. Photos with no faces score 0 on these and sink to the bottom.
SORT_SMILING = "Most smiling"
SORT_EYES_OPEN = "Eyes open"
SORT_NATURAL = "Most natural"
SORT_FRONTAL = "Facing camera"
SORT_OPTIONS = [
    SORT_BEST, SORT_NEWEST, SORT_OLDEST, SORT_LARGEST, SORT_SMALLEST,
    SORT_SMILING, SORT_EYES_OPEN, SORT_NATURAL, SORT_FRONTAL,
]

# Trait each people-sort ranks on (highest first).
_PEOPLE_SORT_TRAIT = {
    SORT_SMILING: "smile_score",
    SORT_EYES_OPEN: "eyes_open_score",
    SORT_NATURAL: "expression_naturalness",
    SORT_FRONTAL: "head_pose_frontal",
}

# View scope (O1): review one duplicate group at a time, or the whole batch
# laid out in a single quality order.
VIEW_GROUPS = "Groups"
VIEW_ALL = "All photos (ranked)"
VIEW_OPTIONS = [VIEW_GROUPS, VIEW_ALL]

# Compare shows photos side by side at a size where focus and eyes can be
# judged; past this many they are too small to compare and slow to open.
MAX_COMPARE = 8


def compare_targets(shown: list, selected_ids: set, view_is_one_group: bool):
    """Which photos Compare should open, plus a note for the user (UX-17).

    Two or more selected photos win; otherwise the current group — but never
    the whole "All photos" view, which can hold 600 photos. Capped at
    MAX_COMPARE, in grid order. Returns ([], reason) when there is nothing
    sensible to compare.
    """
    picked = [p for p in shown if p.id in selected_ids]
    if len(picked) >= 2:
        base = picked
    elif view_is_one_group and len(shown) >= 2:
        base = shown
    elif view_is_one_group:
        return [], "This group has only one photo — nothing to compare."
    else:
        return [], (f"Select 2 to {MAX_COMPARE} photos (Ctrl+click) to compare "
                    "them side by side.")
    if len(base) > MAX_COMPARE:
        return base[:MAX_COMPARE], (
            f"Showing the first {MAX_COMPARE} of {len(base)} photos. "
            "Select the ones you want (Ctrl+click) to choose which.")
    return base, ""


def sort_photos(photos: list, mode: str) -> list:
    """Return photos ordered per the chosen sort mode, filepath as a stable
    tiebreaker so the grid is deterministic (FEAT-05)."""
    if mode == SORT_NEWEST:
        return sorted(photos, key=lambda p: (p.exif_datetime or "", p.filepath),
                      reverse=True)
    if mode == SORT_OLDEST:
        # Missing dates sort last, not first, so undated photos don't masquerade
        # as the oldest.
        return sorted(photos, key=lambda p: (p.exif_datetime or "￿", p.filepath))
    if mode == SORT_LARGEST:
        return sorted(photos, key=lambda p: (-(p.file_size or 0), p.filepath))
    if mode == SORT_SMALLEST:
        return sorted(photos, key=lambda p: (p.file_size or 0, p.filepath))
    trait = _PEOPLE_SORT_TRAIT.get(mode)
    if trait:
        # People photos ranked by the chosen trait; no-face photos (trait 0)
        # fall to the bottom. Quality then filepath break ties.
        return sorted(
            photos,
            key=lambda p: (
                -(getattr(p, trait, 0.0) or 0.0),
                -(p.quality_score or 0.0),
                p.filepath,
            ),
        )
    # SORT_BEST (default): highest quality first.
    return sorted(photos, key=lambda p: (-(p.quality_score or 0), p.filepath))


def cluster_display_label(cluster) -> str:
    """Plain-language label for the cluster list — no developer vocabulary
    like 'Cluster 8 [EXACT] [APPLIED]'. (UX-08)"""
    if cluster.is_exact_dup_group:
        name = "Exact duplicates"
    elif cluster.member_count > 1:
        name = "Similar shots"
    else:
        name = "Single photo"
    text = f"{name} ({cluster.member_count})"
    if cluster.applied:
        text += "  ✓ applied"
    elif cluster.reviewed:
        text += "  ✓ reviewed"
    return text


def _format_size(n: float) -> str:
    n = n or 0
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit in ("B", "KB") else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def quality_rating_100(score: float) -> int:
    """Map the [0,1] quality score to an honest 0–100 rating for display.

    The raw score is a bounded [0,1] value now, but shown as '0.47' it
    reads like false precision and means nothing to a user. A 0–100
    rating is the same information without pretending to be exact. The
    within-group 'Best' badge carries the comparison that actually
    matters — this number is only a rough per-photo cue.
    """
    return max(0, min(100, round(score * 100)))
