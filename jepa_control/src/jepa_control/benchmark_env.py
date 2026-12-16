"""DesktopBench-v0: Deterministic pixel-rendered macOS GUI micro-benchmark for Discrete-ISA JEPA.

Three benchmark tasks spanning HID (Layer 0) and OS/AX (Layer 1):
  1. click_button:      1-step spatial CLICK(x_bin, y_bin) on a target button among distractors
  2. scroll_and_click:  2-step SCROLL_DOWN followed by spatial CLICK(x_bin, y_bin)
  3. focus_app:         1-step semantic FOCUS_APP(app_id) to switch the active macOS app
"""

from __future__ import annotations

from dataclasses import dataclass
import random

import numpy as np

from .isa import GRID_BINS, Instruction, Opcode


IMG_SIZE = 64
CELL_PX = IMG_SIZE // GRID_BINS  # 4x4 pixels per discrete bin

APP_COLORS: list[tuple[int, int, int]] = [
    (40, 120, 230),   # 0: Safari (blue)
    (35, 195, 95),    # 1: Terminal (green)
    (240, 195, 45),   # 2: Notes (yellow)
    (185, 85, 235),   # 3: Finder/Studio (purple)
]


@dataclass
class DesktopState:
    task: str
    active_app: int
    target_app: int
    scroll_offset: int  # 0 = top (target hidden in scroll_and_click), 1 = scrolled (target visible)
    target_bin: tuple[int, int]
    distractors: list[tuple[int, int]]
    clicked_target: bool = False


class DesktopBenchEnv:
    """Fast, deterministic RGB desktop GUI environment with discrete ISA execution."""

    def __init__(self, seed: int = 42) -> None:
        self.rng = random.Random(seed)
        self.state: DesktopState | None = None

    def reset(self, task: str | None = None) -> tuple[np.ndarray, np.ndarray, list[Instruction]]:
        """Reset to a new episode and return (initial_obs, goal_obs, expert_actions)."""
        task_name = task or self.rng.choice(["click_button", "scroll_and_click", "focus_app"])

        if task_name == "focus_app":
            active_app = self.rng.randint(0, len(APP_COLORS) - 1)
            target_app = self.rng.choice([i for i in range(len(APP_COLORS)) if i != active_app])
            st = DesktopState(
                task=task_name,
                active_app=active_app,
                target_app=target_app,
                scroll_offset=0,
                target_bin=(8, 8),
                distractors=[],
                clicked_target=False,
            )
            expert = [Instruction(Opcode.FOCUS_APP, target_app, 0)]
        elif task_name == "scroll_and_click":
            active_app = self.rng.randint(0, len(APP_COLORS) - 1)
            tx = self.rng.randint(3, GRID_BINS - 4)
            ty = self.rng.randint(5, GRID_BINS - 4)
            distractors = self._sample_distractors((tx, ty), count=2)
            st = DesktopState(
                task=task_name,
                active_app=active_app,
                target_app=active_app,
                scroll_offset=0,
                target_bin=(tx, ty),
                distractors=distractors,
                clicked_target=False,
            )
            expert = [
                Instruction(Opcode.SCROLL_DOWN, 0, 0),
                Instruction(Opcode.CLICK, tx, ty),
            ]
        else:  # click_button
            active_app = self.rng.randint(0, len(APP_COLORS) - 1)
            tx = self.rng.randint(3, GRID_BINS - 4)
            ty = self.rng.randint(4, GRID_BINS - 4)
            distractors = self._sample_distractors((tx, ty), count=3)
            st = DesktopState(
                task="click_button",
                active_app=active_app,
                target_app=active_app,
                scroll_offset=1,
                target_bin=(tx, ty),
                distractors=distractors,
                clicked_target=False,
            )
            expert = [Instruction(Opcode.CLICK, tx, ty)]

        self.state = st
        obs_0 = self.render(st)

        # Compute exact goal observation by applying expert actions on a copy
        goal_st = DesktopState(
            task=st.task,
            active_app=st.active_app,
            target_app=st.target_app,
            scroll_offset=st.scroll_offset,
            target_bin=st.target_bin,
            distractors=list(st.distractors),
            clicked_target=st.clicked_target,
        )
        for act in expert:
            goal_st = self._transition(goal_st, act)
        goal_obs = self.render(goal_st)

        return obs_0, goal_obs, expert

    def step(self, action: Instruction) -> tuple[np.ndarray, bool]:
        assert self.state is not None
        self.state = self._transition(self.state, action)
        return self.render(self.state), self.is_done(self.state)

    @staticmethod
    def is_done(st: DesktopState) -> bool:
        if st.task == "focus_app":
            return st.active_app == st.target_app
        return st.clicked_target

    @staticmethod
    def _transition(st: DesktopState, act: Instruction) -> DesktopState:
        nxt = DesktopState(
            task=st.task,
            active_app=st.active_app,
            target_app=st.target_app,
            scroll_offset=st.scroll_offset,
            target_bin=st.target_bin,
            distractors=list(st.distractors),
            clicked_target=st.clicked_target,
        )
        if act.opcode == Opcode.FOCUS_APP and 0 <= act.x_bin < len(APP_COLORS):
            nxt.active_app = act.x_bin
        elif act.opcode == Opcode.SCROLL_DOWN:
            nxt.scroll_offset = 1
        elif act.opcode == Opcode.SCROLL_UP:
            nxt.scroll_offset = 0
        elif act.opcode == Opcode.CLICK:
            if nxt.scroll_offset == 1:
                tx, ty = nxt.target_bin
                # Allow exact bin or 1-bin neighbor tolerance (8x8 px button footprint)
                if abs(act.x_bin - tx) <= 1 and abs(act.y_bin - ty) <= 1:
                    nxt.clicked_target = True
        return nxt

    def _sample_distractors(self, target: tuple[int, int], count: int) -> list[tuple[int, int]]:
        pts: list[tuple[int, int]] = []
        for _ in range(40):
            if len(pts) >= count:
                break
            dx = self.rng.randint(2, GRID_BINS - 3)
            dy = self.rng.randint(4, GRID_BINS - 3)
            if abs(dx - target[0]) <= 2 and abs(dy - target[1]) <= 2:
                continue
            if any(abs(dx - px) <= 2 and abs(dy - py) <= 2 for px, py in pts):
                continue
            pts.append((dx, dy))
        return pts

    @staticmethod
    def render(st: DesktopState) -> np.ndarray:
        """Render DesktopState into a (3, 64, 64) uint8 CHW macOS-style desktop frame."""
        img = np.full((IMG_SIZE, IMG_SIZE, 3), 24, dtype=np.uint8)

        # Top macOS menu bar
        img[0:5, :, :] = (46, 50, 60)
        img[1:4, 2:5, :] = (230, 230, 235)  # Apple icon

        # Bottom dock with 4 app icons
        img[IMG_SIZE - 7 : IMG_SIZE - 1, 14:50, :] = (42, 46, 56)
        for i, col in enumerate(APP_COLORS):
            x0 = 17 + i * 8
            img[IMG_SIZE - 6 : IMG_SIZE - 2, x0 : x0 + 5, :] = col
            if i == st.active_app:
                img[IMG_SIZE - 2 : IMG_SIZE - 1, x0 + 1 : x0 + 4, :] = (255, 255, 255)

        # Main app window frame tinted by active_app
        app_col = APP_COLORS[st.active_app]
        img[7 : IMG_SIZE - 9, 4 : IMG_SIZE - 4, :] = (34, 38, 46)
        # Title bar colored by active_app
        img[7:12, 4 : IMG_SIZE - 4, :] = tuple(int(c * 0.8) for c in app_col)
        # macOS traffic lights
        img[9:11, 6:8, :] = (255, 95, 86)
        img[9:11, 9:11, :] = (255, 189, 46)
        img[9:11, 12:14, :] = (39, 201, 63)

        if st.task == "focus_app":
            # Large centered app emblem inside window
            img[22:42, 22:42, :] = app_col
        else:
            # Scrollbar indicator on right edge
            bar_y0 = 14 if st.scroll_offset == 0 else 32
            img[bar_y0 : bar_y0 + 14, IMG_SIZE - 7 : IMG_SIZE - 5, :] = (130, 145, 170)

            if st.scroll_offset == 0:
                # Top-of-page placeholder lines (target button not yet scrolled into view)
                for row in (16, 24, 32, 40):
                    img[row : row + 3, 10:48, :] = (65, 72, 86)
            else:
                # Distractor gray buttons
                for dx, dy in st.distractors:
                    px, py = dx * CELL_PX, dy * CELL_PX
                    img[max(12, py - 2) : min(54, py + 4), max(6, px - 3) : min(58, px + 5), :] = (82, 88, 104)

                # Target cyan/coral button (turns bright emerald once clicked)
                tx, ty = st.target_bin
                px, py = tx * CELL_PX, ty * CELL_PX
                btn_col = (40, 235, 130) if st.clicked_target else (255, 90, 110)
                img[max(12, py - 2) : min(54, py + 4), max(6, px - 3) : min(58, px + 5), :] = btn_col
                if st.clicked_target:
                    # Success banner at top of window
                    img[13:17, 8:56, :] = (40, 220, 120)

        return np.transpose(img, (2, 0, 1))  # CHW uint8


def generate_dataset(num_episodes: int = 900, seed: int = 42) -> dict[str, np.ndarray]:
    """Generate reward-free (obs_t, action_t, obs_next, obs_goal) tuples for INTACT-JEPA training."""
    env = DesktopBenchEnv(seed=seed)
    obs_t_list: list[np.ndarray] = []
    obs_next_list: list[np.ndarray] = []
    obs_goal_list: list[np.ndarray] = []
    act_list: list[tuple[int, int, int]] = []
    task_ids: list[int] = []
    task_map = {"click_button": 0, "scroll_and_click": 1, "focus_app": 2}

    tasks = ["click_button", "scroll_and_click", "focus_app"]
    for i in range(num_episodes):
        task = tasks[i % len(tasks)]
        obs, goal_obs, expert = env.reset(task=task)
        for act in expert:
            nxt_obs, _ = env.step(act)
            obs_t_list.append(obs)
            obs_next_list.append(nxt_obs)
            obs_goal_list.append(goal_obs)
            act_list.append(act.to_tuple())
            task_ids.append(task_map[task])
            obs = nxt_obs

    return {
        "obs_t": np.stack(obs_t_list, axis=0),
        "obs_next": np.stack(obs_next_list, axis=0),
        "obs_goal": np.stack(obs_goal_list, axis=0),
        "actions": np.array(act_list, dtype=np.int64),
        "task_ids": np.array(task_ids, dtype=np.int64),
    }
