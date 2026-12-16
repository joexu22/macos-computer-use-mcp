"""Train and benchmark Discrete-ISA INTACT-JEPA on DesktopBench-v0 with JSON metrics export."""

from __future__ import annotations

import argparse
import json
import os
import platform
import time

import numpy as np
import torch
import torch.nn.functional as F
from torch.utils.data import DataLoader, TensorDataset

from .benchmark_env import DesktopBenchEnv, generate_dataset
from .isa import GRID_BINS, Instruction, Opcode
from .model import DiscreteIntactJEPA


def pick_device() -> torch.device:
    if torch.backends.mps.is_available():
        return torch.device("mps")
    if torch.cuda.is_available():
        return torch.device("cuda")
    return torch.device("cpu")


def evaluate_closed_loop(
    model: DiscreteIntactJEPA,
    device: torch.device,
    *,
    episodes_per_task: int = 60,
    seed: int = 2026,
) -> dict:
    """Run closed-loop goal-conditioned evaluation (0 search, direct readout) & measure latency."""
    model.eval()
    env = DesktopBenchEnv(seed=seed)
    tasks = ["click_button", "scroll_and_click", "focus_app"]
    results: dict = {}
    latencies_ms: list[float] = []
    grid_hits = np.zeros((GRID_BINS, GRID_BINS), dtype=np.int32)
    grid_trials = np.zeros((GRID_BINS, GRID_BINS), dtype=np.int32)

    with torch.no_grad():
        for task in tasks:
            successes = 0
            op_correct = 0
            op_total = 0
            click_l1_errors: list[float] = []

            for _ in range(episodes_per_task):
                obs, goal_obs, expert = env.reset(task=task)
                g_t = torch.from_numpy(goal_obs).float().unsqueeze(0).to(device) / 255.0
                z_g = model.encode(g_t)

                for step_idx in range(len(expert) + 1):
                    s_t = torch.from_numpy(obs).float().unsqueeze(0).to(device) / 255.0
                    t0 = time.perf_counter()
                    z_t = model.encode(s_t)
                    op_l, x_l, y_l = model.predict_action_logits(z_t, z_g)
                    op_id = int(op_l.argmax(dim=-1).item())
                    xb = int(x_l.argmax(dim=-1).item())
                    yb = int(y_l.argmax(dim=-1).item())
                    latencies_ms.append((time.perf_counter() - t0) * 1000.0)

                    pred = Instruction.from_tuple((op_id, xb, yb))
                    if step_idx < len(expert):
                        gt = expert[step_idx]
                        op_total += 1
                        if pred.opcode == gt.opcode:
                            op_correct += 1
                        if gt.opcode == Opcode.CLICK:
                            l1 = abs(pred.x_bin - gt.x_bin) + abs(pred.y_bin - gt.y_bin)
                            click_l1_errors.append(l1)
                            grid_trials[gt.y_bin, gt.x_bin] += 1
                            if l1 <= 1:
                                grid_hits[gt.y_bin, gt.x_bin] += 1

                    obs, done = env.step(pred)
                    if done:
                        successes += 1
                        break

            results[task] = {
                "sr_pct": round(100.0 * successes / episodes_per_task, 2),
                "opcode_acc_pct": round(100.0 * op_correct / max(1, op_total), 2),
                "click_l1_bins": round(float(np.mean(click_l1_errors)), 3) if click_l1_errors else 0.0,
            }

    results["_summary"] = {
        "macro_sr_pct": round(float(np.mean([results[t]["sr_pct"] for t in tasks])), 2),
        "median_latency_ms": round(float(np.median(latencies_ms)), 3),
        "p95_latency_ms": round(float(np.percentile(latencies_ms, 95)), 3),
        "p99_latency_ms": round(float(np.percentile(latencies_ms, 99)), 3),
    }
    results["_spatial_grid"] = {
        "bins": GRID_BINS,
        "hits": grid_hits.tolist(),
        "trials": grid_trials.tolist(),
    }
    return results


def train_and_benchmark(
    epochs: int = 12,
    num_episodes: int = 1200,
    batch_size: int = 64,
    metrics_out: str | None = None,
) -> dict:
    device = pick_device()
    print(f"🧪 Discrete-ISA INTACT-JEPA Benchmark (DesktopBench-v0) | device={device}")

    t_data = time.perf_counter()
    data = generate_dataset(num_episodes=num_episodes, seed=42)
    n_samples = len(data["actions"])
    print(f"📦 Generated {n_samples} reward-free transitions from {num_episodes} episodes in {time.perf_counter() - t_data:.2f}s")

    ds = TensorDataset(
        torch.from_numpy(data["obs_t"]),
        torch.from_numpy(data["obs_next"]),
        torch.from_numpy(data["obs_goal"]),
        torch.from_numpy(data["actions"]),
    )
    loader = DataLoader(ds, batch_size=batch_size, shuffle=True)

    model = DiscreteIntactJEPA(latent_dim=128).to(device)
    opt = torch.optim.AdamW(model.parameters(), lr=1.5e-3, weight_decay=1e-4)

    baseline = evaluate_closed_loop(model, device, episodes_per_task=40, seed=777)
    print(f"📉 Untrained baseline Macro SR: {baseline['_summary']['macro_sr_pct']:.1f}%\n")

    epoch_history: list[dict] = []
    t_train = time.perf_counter()
    for ep in range(1, epochs + 1):
        model.train()
        tot_jepa = 0.0
        tot_act = 0.0
        tot_var = 0.0
        latent_stds: list[float] = []

        for obs_t, obs_next, obs_goal, act in loader:
            obs_t = obs_t.float().to(device) / 255.0
            obs_next = obs_next.float().to(device) / 255.0
            obs_goal = obs_goal.float().to(device) / 255.0
            act = act.long().to(device)

            z_t = model.encode(obs_t)
            z_next_online = model.encode(obs_next)
            z_goal_online = model.encode(obs_goal)
            with torch.no_grad():
                z_next_target = model.encode_target(obs_next)

            z_next_pred = model.predict_next_latent(z_t, act)
            loss_jepa = F.smooth_l1_loss(z_next_pred, z_next_target)
            loss_var = model.variance_loss(z_t) + model.variance_loss(z_next_online)

            op_l1, x_l1, y_l1 = model.predict_action_logits(z_t, z_next_online)
            op_l2, x_l2, y_l2 = model.predict_action_logits(z_t, z_goal_online)

            def _isa_loss(op_l, x_l, y_l):
                l_op = F.cross_entropy(op_l, act[:, 0])
                uses_x = (act[:, 0] == Opcode.CLICK) | (act[:, 0] == Opcode.FOCUS_APP)
                uses_y = act[:, 0] == Opcode.CLICK
                l_x = F.cross_entropy(x_l[uses_x], act[uses_x, 1]) if uses_x.any() else 0.0
                l_y = F.cross_entropy(y_l[uses_y], act[uses_y, 2]) if uses_y.any() else 0.0
                return l_op + l_x + l_y

            loss_act = 0.5 * _isa_loss(op_l1, x_l1, y_l1) + 0.5 * _isa_loss(op_l2, x_l2, y_l2)
            loss = loss_jepa + 0.5 * loss_var + loss_act

            opt.zero_grad()
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 2.0)
            opt.step()
            model.update_ema()

            tot_jepa += float(loss_jepa.item())
            tot_act += float(loss_act.item())
            tot_var += float(loss_var.item())
            latent_stds.append(float(z_t.detach().std(dim=0).mean().item()))

        nb = max(1, len(loader))
        rec = {
            "epoch": ep,
            "jepa_loss": round(tot_jepa / nb, 5),
            "isa_loss": round(tot_act / nb, 5),
            "var_loss": round(tot_var / nb, 5),
            "latent_std": round(float(np.mean(latent_stds)), 4),
        }
        epoch_history.append(rec)

        if ep in (1, 3, 6, epochs):
            print(
                f"Epoch {ep:2d}/{epochs} | jepa={rec['jepa_loss']:.4f} | isa={rec['isa_loss']:.4f} "
                f"| var={rec['var_loss']:.4f} | latent_std={rec['latent_std']:.3f}"
            )

    train_s = round(time.perf_counter() - t_train, 2)
    print(f"\n⏱️  Training finished in {train_s:.1f}s")

    metrics = evaluate_closed_loop(model, device, episodes_per_task=60, seed=2026)
    print("\n📊 Closed-Loop Benchmark Results (DesktopBench-v0, 0-search direct readout):")
    print(f"{'Task':<20} {'Success Rate':>14} {'Opcode Acc':>14} {'Click L1 (bins)':>16}")
    print("-" * 68)
    for task in ("click_button", "scroll_and_click", "focus_app"):
        m = metrics[task]
        l1_str = f"{m['click_l1_bins']:.2f}" if task != "focus_app" else "n/a"
        print(f"{task:<20} {m['sr_pct']:>13.1f}% {m['opcode_acc_pct']:>13.1f}% {l1_str:>16}")
    print("-" * 68)
    s = metrics["_summary"]
    print(
        f"Macro SR: {s['macro_sr_pct']:.1f}%  |  "
        f"Inference Latency: median={s['median_latency_ms']:.2f} ms, p95={s['p95_latency_ms']:.2f} ms"
    )

    payload = {
        "meta": {
            "benchmark": "DesktopBench-v0",
            "device": str(device),
            "platform": platform.platform(),
            "epochs": epochs,
            "num_episodes": num_episodes,
            "num_transitions": n_samples,
            "train_seconds": train_s,
            "grid_bins": GRID_BINS,
        },
        "epoch_history": epoch_history,
        "baseline": {
            "click_button": baseline["click_button"],
            "scroll_and_click": baseline["scroll_and_click"],
            "focus_app": baseline["focus_app"],
            "macro_sr_pct": baseline["_summary"]["macro_sr_pct"],
        },
        "trained": {
            "click_button": metrics["click_button"],
            "scroll_and_click": metrics["scroll_and_click"],
            "focus_app": metrics["focus_app"],
            "summary": metrics["_summary"],
            "spatial_grid": metrics["_spatial_grid"],
        },
        "latency_comparison_ms": [
            {"system": "Discrete-ISA INTACT-JEPA (MPS)", "latency_ms": s["median_latency_ms"], "category": "JEPA Local"},
            {"system": "macOS AXUIElement Tree Query", "latency_ms": 15.0, "category": "OS Local"},
            {"system": "Brain 1 Voice (gemini-4-live)", "latency_ms": 1200.0, "category": "Cloud Live"},
            {"system": "Brain 2 Planner (gemini-4-neon)", "latency_ms": 3500.0, "category": "Cloud VLM"},
        ],
    }

    if metrics_out:
        os.makedirs(os.path.dirname(os.path.abspath(metrics_out)), exist_ok=True)
        with open(metrics_out, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)
        print(f"💾 Saved structured metrics to {metrics_out}")

    return payload


def main() -> None:
    parser = argparse.ArgumentParser(description="Train & benchmark Discrete-ISA INTACT-JEPA on DesktopBench-v0.")
    parser.add_argument("--epochs", type=int, default=12)
    parser.add_argument("--episodes", type=int, default=1200)
    parser.add_argument("--batch-size", type=int, default=64)
    parser.add_argument("--metrics-out", default=None, help="Optional path to save structured JSON metrics")
    args = parser.parse_args()
    train_and_benchmark(
        epochs=args.epochs,
        num_episodes=args.episodes,
        batch_size=args.batch_size,
        metrics_out=args.metrics_out,
    )


if __name__ == "__main__":
    main()
