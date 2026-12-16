"""Train and benchmark Discrete-ISA INTACT-JEPA on DesktopBench-v0 with full quantitative metrics."""

from __future__ import annotations

import argparse
import time

import numpy as np
import torch
import torch.nn.functional as F
from torch.utils.data import DataLoader, TensorDataset

from .benchmark_env import DesktopBenchEnv, generate_dataset
from .isa import Instruction, Opcode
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
    episodes_per_task: int = 50,
    seed: int = 999,
) -> dict[str, dict[str, float]]:
    """Run closed-loop goal-conditioned evaluation (0 search, direct readout) & measure latency."""
    model.eval()
    env = DesktopBenchEnv(seed=seed)
    tasks = ["click_button", "scroll_and_click", "focus_app"]
    results: dict[str, dict[str, float]] = {}
    latencies_ms: list[float] = []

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

                done = False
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
                            click_l1_errors.append(abs(pred.x_bin - gt.x_bin) + abs(pred.y_bin - gt.y_bin))

                    obs, done = env.step(pred)
                    if done:
                        successes += 1
                        break

            results[task] = {
                "sr_pct": 100.0 * successes / episodes_per_task,
                "opcode_acc_pct": 100.0 * op_correct / max(1, op_total),
                "click_l1_bins": float(np.mean(click_l1_errors)) if click_l1_errors else 0.0,
            }

    results["_summary"] = {
        "macro_sr_pct": float(np.mean([results[t]["sr_pct"] for t in tasks])),
        "median_latency_ms": float(np.median(latencies_ms)),
        "p95_latency_ms": float(np.percentile(latencies_ms, 95)),
    }
    return results


def train_and_benchmark(epochs: int = 12, num_episodes: int = 1200, batch_size: int = 64) -> None:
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

    # Evaluate untrained baseline
    base = evaluate_closed_loop(model, device, episodes_per_task=40, seed=777)
    print(f"📉 Untrained baseline Macro SR: {base['_summary']['macro_sr_pct']:.1f}%\n")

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

            # 1. Forward JEPA latent prediction loss
            z_next_pred = model.predict_next_latent(z_t, act)
            loss_jepa = F.smooth_l1_loss(z_next_pred, z_next_target)

            # 2. Anti-collapse variance regularization
            loss_var = model.variance_loss(z_t) + model.variance_loss(z_next_online)

            # 3. Isomorphic Intent-to-Action loss (both local transition intent & deployable goal intent)
            op_l1, x_l1, y_l1 = model.predict_action_logits(z_t, z_next_online)
            op_l2, x_l2, y_l2 = model.predict_action_logits(z_t, z_goal_online)

            def _isa_loss(op_l, x_l, y_l):
                l_op = F.cross_entropy(op_l, act[:, 0])
                # Mask x_bin / y_bin losses to actions that use them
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

        if ep in (1, 3, 6, epochs):
            nb = max(1, len(loader))
            print(
                f"Epoch {ep:2d}/{epochs} | jepa={tot_jepa/nb:.4f} | isa={tot_act/nb:.4f} "
                f"| var={tot_var/nb:.4f} | latent_std={np.mean(latent_stds):.3f}"
            )

    train_s = time.perf_counter() - t_train
    print(f"\n⏱️  Training finished in {train_s:.1f}s")

    # Closed-loop benchmark evaluation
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


def main() -> None:
    parser = argparse.ArgumentParser(description="Train & benchmark Discrete-ISA INTACT-JEPA on DesktopBench-v0.")
    parser.add_argument("--epochs", type=int, default=12)
    parser.add_argument("--episodes", type=int, default=1200)
    parser.add_argument("--batch-size", type=int, default=64)
    args = parser.parse_args()
    train_and_benchmark(epochs=args.epochs, num_episodes=args.episodes, batch_size=args.batch_size)


if __name__ == "__main__":
    main()
