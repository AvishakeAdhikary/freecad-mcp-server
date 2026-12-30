"""Finds component positions that satisfy a set of mates (least squares, minimal motion).

FreeCAD's own solver keeps an assembly together, but which of several valid positions it
lands in depends on where it starts, and it reports failures as a bare number. This one
puts components at the intended position first, tells which mate is unsatisfied, and
counts the freedoms that are left. It is plain maths on 4x4 matrices.
"""

from __future__ import annotations

import math

import numpy as np

TOLERANCE = 1e-6


def matrix(placement) -> np.ndarray:
    return np.array(placement.toMatrix().A, dtype=float).reshape(4, 4)


def _spin(vector: np.ndarray) -> np.ndarray:
    """Rotation matrix for a rotation vector."""
    angle = float(np.linalg.norm(vector))
    if angle < 1e-15:
        return np.eye(3)
    x, y, z = vector / angle
    k = np.array([[0, -z, y], [z, 0, -x], [-y, x, 0]])
    return np.eye(3) + math.sin(angle) * k + (1 - math.cos(angle)) * (k @ k)


def moved(pose: np.ndarray, step: np.ndarray, centre: np.ndarray, scale: float) -> np.ndarray:
    """``pose`` turned about the world point ``centre`` by step[3:]/scale, then shifted by step[:3]."""
    turn = _spin(step[3:] / scale)
    out = np.eye(4)
    out[:3, :3] = turn @ pose[:3, :3]
    out[:3, 3] = turn @ (pose[:3, 3] - centre) + centre + step[:3]
    return out


class Problem:
    """``residuals(poses) -> list of millimetre-sized errors``, zero when satisfied."""

    def __init__(self, poses: dict, moving: list, residuals, centres: dict, scale: float):
        self.poses = dict(poses)
        self.moving = list(moving)
        self.residuals = residuals
        self.centres = centres
        self.scale = max(scale, 1.0)

    def _errors(self, poses: dict) -> np.ndarray:
        return np.array(self.residuals(poses, self.scale), dtype=float)

    def _step(self, poses: dict, x: np.ndarray) -> dict:
        out = dict(poses)
        for i, key in enumerate(self.moving):
            pose = poses[key]
            centre = pose[:3, :3] @ self.centres[key] + pose[:3, 3]
            out[key] = moved(pose, x[6 * i : 6 * i + 6], centre, self.scale)
        return out

    def jacobian(self, poses: dict, base: np.ndarray) -> np.ndarray:
        size = 6 * len(self.moving)
        h = 1e-6 * self.scale
        out = np.zeros((len(base), size))
        for j in range(size):
            x = np.zeros(size)
            x[j] = h
            ahead = self._errors(self._step(poses, x))
            x[j] = -h
            out[:, j] = (ahead - self._errors(self._step(poses, x))) / (2 * h)
        return out

    def solve(self, rounds: int = 60) -> tuple[dict, float]:
        """The poses reached and the largest remaining error."""
        poses = dict(self.poses)
        errors = self._errors(poses)
        damping = 1e-9
        for _ in range(rounds):
            if not len(errors) or np.max(np.abs(errors)) < TOLERANCE * 1e-3:
                break
            jac = self.jacobian(poses, errors)
            better = False
            for _attempt in range(12):
                x = self._least_squares(jac, errors, damping)
                turn = (
                    max((np.linalg.norm(x[i + 3 : i + 6]) for i in range(0, len(x), 6)), default=0.0)
                    / self.scale
                )
                if turn > 0.5:
                    x = x * (0.5 / turn)
                trial = self._step(poses, x)
                trial_errors = self._errors(trial)
                if np.sum(trial_errors**2) < np.sum(errors**2):
                    better = True
                    damping = max(damping * 0.1, 1e-12)
                    break
                damping = max(damping, 1e-9) * 10
            if not better:
                break
            poses, errors = trial, trial_errors
        return poses, float(np.max(np.abs(errors))) if len(errors) else 0.0

    @staticmethod
    def _least_squares(jac: np.ndarray, errors: np.ndarray, damping: float) -> np.ndarray:
        if damping <= 1e-9:
            return -np.linalg.lstsq(jac, errors, rcond=1e-9)[0]  # smallest motion that fits
        size = jac.shape[1]
        return -np.linalg.solve(jac.T @ jac + damping * np.eye(size), jac.T @ errors)

    def freedoms(self) -> int:
        """Independent motions the residuals still allow."""
        errors = self._errors(self.poses)
        size = 6 * len(self.moving)
        if not len(errors):
            return size
        return size - rank(self.jacobian(self.poses, errors))


def rank(jac: np.ndarray) -> int:
    if not jac.size:
        return 0
    singular = np.linalg.svd(jac, compute_uv=False)
    return int(np.sum(singular > 1e-5))


def align(pose: np.ndarray, centre: np.ndarray, current: np.ndarray, wanted: np.ndarray) -> np.ndarray:
    """``pose`` turned the shortest way so the world direction ``current`` becomes ``wanted``."""
    a, b = current / np.linalg.norm(current), wanted / np.linalg.norm(wanted)
    cross = np.cross(a, b)
    sine, cosine = float(np.linalg.norm(cross)), float(np.dot(a, b))
    if sine < 1e-9:
        if cosine > 0:
            return pose
        # Opposite: any perpendicular axis works; prefer one of the world axes.
        axis = np.eye(3)[int(np.argmin(np.abs(a)))]
        axis = axis - a * np.dot(a, axis)
        vector = axis / np.linalg.norm(axis) * math.pi
    else:
        vector = cross / sine * math.atan2(sine, cosine)
    out = np.eye(4)
    turn = _spin(vector)
    world = pose[:3, :3] @ centre + pose[:3, 3]
    out[:3, :3] = turn @ pose[:3, :3]
    out[:3, 3] = turn @ (pose[:3, 3] - world) + world
    return out
