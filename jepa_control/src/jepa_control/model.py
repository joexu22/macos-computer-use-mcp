"""Compact Discrete-ISA INTACT-JEPA World Model & Direct Intent-to-Action Controller."""

from __future__ import annotations

import copy

import torch
import torch.nn as nn
import torch.nn.functional as F

from .isa import GRID_BINS, NUM_OPCODES


class SpatialEncoder(nn.Module):
    """Encodes a (3, 64, 64) desktop frame into a compact latent z while preserving spatial layout."""

    def __init__(self, latent_dim: int = 128) -> None:
        super().__init__()
        self.conv = nn.Sequential(
            nn.Conv2d(3, 32, kernel_size=4, stride=2, padding=1),   # 32x32
            nn.GroupNorm(4, 32),
            nn.GELU(),
            nn.Conv2d(32, 64, kernel_size=4, stride=2, padding=1),  # 16x16
            nn.GroupNorm(8, 64),
            nn.GELU(),
            nn.Conv2d(64, 96, kernel_size=4, stride=2, padding=1),  # 8x8
            nn.GroupNorm(8, 96),
            nn.GELU(),
            nn.Conv2d(96, 64, kernel_size=4, stride=2, padding=1),  # 4x4 (preserves exact spatial quadrants!)
            nn.GroupNorm(8, 64),
            nn.GELU(),
        )
        self.proj = nn.Sequential(
            nn.Flatten(),
            nn.Linear(64 * 4 * 4, 256),
            nn.LayerNorm(256),
            nn.GELU(),
            nn.Linear(256, latent_dim),
            nn.LayerNorm(latent_dim),
        )

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.proj(self.conv(x))


class DiscreteIntactJEPA(nn.Module):
    """End-to-end JEPA world model + isomorphic direct intent-to-action ISA readout.

    Components:
      1. Online encoder E(s_t) -> z_t and EMA target encoder E_bar(s_{t+1}) -> z_{t+1}
      2. Forward latent predictor P(z_t, a_t) -> z_hat_{t+1} (pure latent-space JEPA prediction)
      3. Direct intent-to-action head I(z_t, z_intent) -> (opcode_logits, x_logits, y_logits)
         Trained on both local (z_t, z_{t+1}) and goal (z_t, z_goal) intent pairs!
    """

    def __init__(self, latent_dim: int = 128, ema_decay: float = 0.99) -> None:
        super().__init__()
        self.latent_dim = latent_dim
        self.ema_decay = ema_decay

        self.encoder = SpatialEncoder(latent_dim=latent_dim)
        self.target_encoder = copy.deepcopy(self.encoder)
        for p in self.target_encoder.parameters():
            p.requires_grad = False

        # Discrete ISA action embeddings
        self.op_emb = nn.Embedding(NUM_OPCODES, 32)
        self.x_emb = nn.Embedding(GRID_BINS, 32)
        self.y_emb = nn.Embedding(GRID_BINS, 32)

        # Forward JEPA latent predictor: (z_t, a_emb) -> z_hat_{t+1}
        self.predictor = nn.Sequential(
            nn.Linear(latent_dim + 96, 256),
            nn.LayerNorm(256),
            nn.GELU(),
            nn.Linear(256, latent_dim),
        )

        # Isomorphic intent-to-action controller: (z_t, z_intent, z_intent - z_t) -> discrete ISA
        self.intent_trunk = nn.Sequential(
            nn.Linear(latent_dim * 3, 256),
            nn.LayerNorm(256),
            nn.GELU(),
            nn.Linear(256, 192),
            nn.LayerNorm(192),
            nn.GELU(),
        )
        self.op_head = nn.Linear(192, NUM_OPCODES)
        self.x_head = nn.Linear(192, GRID_BINS)
        self.y_head = nn.Linear(192, GRID_BINS)

    @torch.no_grad()
    def update_ema(self) -> None:
        for p_online, p_target in zip(self.encoder.parameters(), self.target_encoder.parameters()):
            p_target.data.mul_(self.ema_decay).add_(p_online.data, alpha=1.0 - self.ema_decay)

    def encode(self, img: torch.Tensor) -> torch.Tensor:
        return self.encoder(img)

    @torch.no_grad()
    def encode_target(self, img: torch.Tensor) -> torch.Tensor:
        return self.target_encoder(img)

    def predict_next_latent(self, z_t: torch.Tensor, actions: torch.Tensor) -> torch.Tensor:
        a_emb = torch.cat(
            [self.op_emb(actions[:, 0]), self.x_emb(actions[:, 1]), self.y_emb(actions[:, 2])],
            dim=-1,
        )
        return self.predictor(torch.cat([z_t, a_emb], dim=-1))

    def predict_action_logits(
        self, z_t: torch.Tensor, z_intent: torch.Tensor
    ) -> tuple[torch.Tensor, torch.Tensor, torch.Tensor]:
        feat = self.intent_trunk(torch.cat([z_t, z_intent, z_intent - z_t], dim=-1))
        return self.op_head(feat), self.x_head(feat), self.y_head(feat)

    @staticmethod
    def variance_loss(z: torch.Tensor, target_std: float = 0.5) -> torch.Tensor:
        """VICReg-style variance regularizer preventing JEPA representation collapse."""
        std = torch.sqrt(z.var(dim=0) + 1e-4)
        return F.relu(target_std - std).mean()
