"""Tell people apart: which faces in a folder belong to the same person (FEAT-08).

A face print is a list of 128 numbers from an offline model; the prints of one
person point the same way. Pure logic on arrays: no Qt, no files, no pictures.

Prints of one event all lean the same way (same light, same kind of faces), which
makes strangers look alike. Taking that shared part away before comparing cut the
score that 1 in 1,000 pairs of different people reach from 0.56 to 0.40 (5,244 pairs
from 141 wedding photos), while one person's pairs stayed at about 0.8.
"""
from collections import defaultdict
from typing import Sequence

import numpy as np

PRINT_SIZE = 128

# Two faces scoring this high before the shared part is removed are the same person.
_CERTAIN_RAW = 0.62
# How alike a face and the average of a person must be to belong to them ...
JOIN = 0.42
# ... and two groups' averages to be one person seen in two ways.
_MERGE = 0.52
# The shared part is only known once many people were seen; with this many it is half
# taken away, so a folder full of one child doesn't have the child removed.
_PEOPLE_FOR_HALF = 15
_ROUNDS = 6
# People seen together in more than this share of their photos are two people.
_TOGETHER = 0.1

_CLOSEST = 5        # a face is compared with its five closest examples of a person
_CHUNK = 4096


def unit(vectors: np.ndarray) -> np.ndarray:
    lengths = np.linalg.norm(vectors, axis=-1, keepdims=True)
    return vectors / np.maximum(lengths, 1e-9)


def likeness(vectors: np.ndarray, examples: np.ndarray, same_set: bool = False) -> np.ndarray:
    """How alike each vector is to a person, by the closest of the person's examples.

    One person looks different side-on, laughing or in sunglasses; the average of
    all examples would miss that. With `same_set` a face doesn't count as its own.
    """
    result = np.full(len(vectors), -1.0, dtype=np.float32)
    if len(examples) == 0:
        return result
    for start in range(0, len(vectors), _CHUNK):
        scores = vectors[start:start + _CHUNK] @ examples.T
        if same_set:
            scores[scores > 0.9999] = -1.0
        count = min(_CLOSEST, scores.shape[1])
        closest = np.partition(scores, scores.shape[1] - count, axis=1)[:, -count:]
        result[start:start + _CHUNK] = closest.mean(axis=1)
    return result


def centres_of(vectors: np.ndarray, labels: np.ndarray) -> np.ndarray:
    """The average direction of each group."""
    sums = np.zeros((int(labels.max()) + 1, vectors.shape[1]), dtype=np.float32)
    np.add.at(sums, labels, vectors)
    return unit(sums)


def _renumber(labels: np.ndarray) -> np.ndarray:
    return np.unique(labels, return_inverse=True)[1].reshape(-1)


def _first_pass(vectors: np.ndarray, photos: np.ndarray, order: np.ndarray, join: float) -> np.ndarray:
    """Each face joins the group it is most like, or founds one. Never a group that
    already has a face from the same photo: that is somebody standing next to them."""
    labels = np.empty(len(vectors), dtype=int)
    sums = np.zeros((256, vectors.shape[1]), dtype=np.float32)
    directions = np.zeros_like(sums)
    used = 0
    groups_in: dict[int, list[int]] = defaultdict(list)     # by photo
    for i in order:
        beside = groups_in[int(photos[i])]
        if used:
            scores = directions[:used] @ vectors[i]
            scores[beside] = -1.0
            group = int(np.argmax(scores))
            if scores[group] >= join:
                labels[i] = group
                beside.append(group)
                sums[group] += vectors[i]
                directions[group] = unit(sums[group])
                continue
        if used == len(sums):
            sums = np.concatenate([sums, np.zeros_like(sums)])
            directions = np.concatenate([directions, np.zeros_like(directions)])
        labels[i] = used
        beside.append(used)
        sums[used] = directions[used] = vectors[i]
        used += 1
    return labels


def _merge_groups(vectors: np.ndarray, photos: np.ndarray, labels: np.ndarray, bar: float) -> np.ndarray:
    """Join the groups that look like one person, most alike first."""
    labels = _renumber(labels)
    count = labels.max() + 1
    sums = np.zeros((count, vectors.shape[1]), dtype=np.float32)
    np.add.at(sums, labels, vectors)
    directions = unit(sums)
    in_photos: list[set[int]] = [set() for _ in range(count)]
    for group, photo in zip(labels.tolist(), photos.tolist()):
        in_photos[group].add(photo)

    scores = directions @ directions.T
    np.fill_diagonal(scores, -1.0)
    # Best partner of each group, so finding the best pair doesn't scan every pair.
    partner = scores.argmax(axis=1)
    best = scores[np.arange(count), partner]
    joined_to = np.arange(count)

    def look_again(groups) -> None:
        partner[groups] = scores[groups].argmax(axis=1)
        best[groups] = scores[groups, partner[groups]]

    while True:
        one = int(best.argmax())
        if best[one] < bar:
            break
        two = int(partner[one])
        together = len(in_photos[one] & in_photos[two])
        if together > _TOGETHER * min(len(in_photos[one]), len(in_photos[two])):
            scores[one, two] = scores[two, one] = -1.0      # seen side by side: two people
            look_again(np.array([one, two]))
            continue
        joined_to[joined_to == two] = one
        in_photos[one] |= in_photos[two]
        sums[one] += sums[two]
        directions[one] = unit(sums[one])
        scores[two, :] = scores[:, two] = -1.0
        alive = np.flatnonzero(joined_to == np.arange(count))
        scores[one, alive] = scores[alive, one] = directions[alive] @ directions[one]
        scores[one, one] = -1.0
        best[two] = -1.0
        better = alive[scores[alive, one] > best[alive]]
        partner[better], best[better] = one, scores[better, one]
        stale = alive[np.isin(partner[alive], (one, two))]
        look_again(np.append(stale, one))
    return _renumber(joined_to[labels])


def _group(vectors: np.ndarray, photos: np.ndarray, order: np.ndarray,
           join: float, merge: float) -> np.ndarray:
    labels = _first_pass(vectors, photos, order, join)
    for _ in range(_ROUNDS):
        labels = _merge_groups(vectors, photos, labels, merge)
        directions = centres_of(vectors, labels)
        nearest = np.empty_like(labels)
        score = np.empty(len(vectors), dtype=np.float32)
        for start in range(0, len(vectors), _CHUNK):
            part = vectors[start:start + _CHUNK] @ directions.T
            nearest[start:start + _CHUNK] = part.argmax(axis=1)
            score[start:start + _CHUNK] = part.max(axis=1)
        moved = np.where(score >= join, nearest, labels)
        if np.array_equal(moved, labels):
            break
        labels = _renumber(moved)
    return labels


def _clearest_first(quality: Sequence[float]) -> np.ndarray:
    return np.argsort(-np.asarray(quality, dtype=float), kind="stable")


def find_shared_part(prints: np.ndarray, photos: Sequence[int], quality: Sequence[float]) -> np.ndarray:
    """What the faces of this folder have in common, counting each person once."""
    if len(prints) == 0:
        return np.zeros(PRINT_SIZE, dtype=np.float32)
    labels = _group(prints, np.asarray(photos), _clearest_first(quality), _CERTAIN_RAW, _CERTAIN_RAW)
    people = int(labels.max()) + 1
    return centres_of(prints, labels).mean(axis=0) * people / (people + _PEOPLE_FOR_HALF)


def without_shared_part(prints: np.ndarray, shared: np.ndarray) -> np.ndarray:
    return unit(prints - shared)


def group_faces(vectors: np.ndarray, photos: Sequence[int], quality: Sequence[float]) -> np.ndarray:
    """A person number for every face; faces of one person get the same number.

    `vectors` are prints without their shared part. `photos` says which photo each
    face is in: people seen side by side are kept apart. `quality` puts clear faces
    first, because the first ones found the groups.
    """
    if len(vectors) == 0:
        return np.zeros(0, dtype=int)
    return _group(vectors, np.asarray(photos), _clearest_first(quality), JOIN, _MERGE)
