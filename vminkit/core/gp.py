"""GP surrogate (논문 python/src/surrogate.py 와 같은 모델).

mu    : ExactGP, Matern 5/2 + ARD (모든 입력축)
sigma : ExactGP, log sigma 에 Matern 5/2 + ARD (논문 D-16: read Vmin RMSE 8.35 → 4.04 mV)
MC 잡음 반영 (noise-aware): sem_mu = sigma/√N, sem_sigma = sigma/√(2N) 를 고정 잡음으로 주고
추가 잡음은 학습 (FixedNoiseGaussianLikelihood, learn_additional_noise=True).

입력 X 는 함수 안에서 표준화한다 (호출하는 쪽은 원래 단위 그대로).
저장 파일(bundle)에는 학습 X, y, 잡음까지 들어 있어서 데이터셋 없이 다시 불러올 수 있다
(사내 로컬 파일 전용. torch.load(weights_only=False) 를 쓰므로 남이 준 파일은 열지 말 것).
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np
import torch
import gpytorch

BUNDLE_VERSION = 1
SIGMA_MODEL = "log_full_ard"


def pick_device(want: str = "auto") -> str:
    if want == "auto":
        return "cuda" if torch.cuda.is_available() else "cpu"
    if want.startswith("cuda") and not torch.cuda.is_available():
        raise SystemExit("--device cuda 를 줬지만 torch 가 GPU 를 못 찾습니다 (CUDA 빌드 torch 인지 확인)")
    return want


class StandardScaler:
    def __init__(self) -> None:
        self.mean_: Optional[np.ndarray] = None
        self.std_: Optional[np.ndarray] = None

    def fit(self, X: np.ndarray) -> "StandardScaler":
        self.mean_ = X.mean(axis=0)
        std = X.std(axis=0, ddof=0)
        std[std == 0] = 1.0  # 상수 축 (예: wl_ratio 를 안 쓰는 노드)
        self.std_ = std
        return self

    def transform(self, X: np.ndarray) -> np.ndarray:
        assert self.mean_ is not None and self.std_ is not None
        return (X - self.mean_) / self.std_


class ExactGPModel(gpytorch.models.ExactGP):
    def __init__(self, x, y, likelihood) -> None:
        super().__init__(x, y, likelihood)
        self.mean_module = gpytorch.means.ConstantMean()
        self.covar_module = gpytorch.kernels.ScaleKernel(
            gpytorch.kernels.MaternKernel(nu=2.5, ard_num_dims=x.shape[-1]))

    def forward(self, x):
        return gpytorch.distributions.MultivariateNormal(self.mean_module(x), self.covar_module(x))


class Surrogate:
    def __init__(self, device: str = "cpu") -> None:
        self.device = device
        self.scaler = StandardScaler()
        self.mu_gp: Optional[ExactGPModel] = None
        self.sigma_gp: Optional[ExactGPModel] = None
        self.x_train: Optional[np.ndarray] = None
        self.y_train: Optional[np.ndarray] = None
        self.y_noise: Optional[np.ndarray] = None

    # -- 내부 ---------------------------------------------------------------
    def _t(self, a: np.ndarray) -> torch.Tensor:
        return torch.from_numpy(np.asarray(a, dtype=np.float32)).to(self.device)

    def _likelihood(self, col: int):
        if self.y_noise is None:
            return gpytorch.likelihoods.GaussianLikelihood()
        noise = self.y_noise[:, col]
        if col == 1:  # log sigma 로 학습하므로 sd(log s) = sd(s)/s
            noise = noise / self.y_train[:, 1]
        return gpytorch.likelihoods.FixedNoiseGaussianLikelihood(
            noise=self._t(noise ** 2), learn_additional_noise=True)

    def _build(self) -> Tuple[torch.Tensor, torch.Tensor, torch.Tensor]:
        assert self.x_train is not None and self.y_train is not None
        xt = self._t(self.scaler.transform(self.x_train))
        ymu = self._t(self.y_train[:, 0])
        ysg = self._t(np.log(self.y_train[:, 1]))
        self.mu_gp = ExactGPModel(xt, ymu, self._likelihood(0)).to(self.device)
        self.sigma_gp = ExactGPModel(xt, ysg, self._likelihood(1)).to(self.device)
        return xt, ymu, ysg

    # -- 학습 ---------------------------------------------------------------
    def fit(self, X: np.ndarray, y: np.ndarray, y_noise: Optional[np.ndarray] = None,
            n_iter: int = 150, lr: float = 0.1,
            log: Callable[[str], None] = print) -> Dict[str, List[float]]:
        """X: (N, d) 원래 단위, y: (N, 2) [mu, sigma] (V), y_noise: (N, 2) [sem_mu, sem_sigma]."""
        y = np.asarray(y, dtype=np.float64)
        if not (np.all(np.isfinite(y)) and np.all(y[:, 1] > 0)):
            raise ValueError("y 에 NaN/inf 가 있거나 sigma <= 0 인 행이 있습니다")
        self.x_train = np.asarray(X, dtype=np.float64).copy()
        self.y_train = y.copy()
        self.y_noise = None if y_noise is None else np.asarray(y_noise, dtype=np.float64).copy()
        self.scaler.fit(self.x_train)
        xt, _, _ = self._build()

        hist: Dict[str, List[float]] = {}
        for name, gp in (("mu", self.mu_gp), ("sigma", self.sigma_gp)):
            gp.train(); gp.likelihood.train()
            opt = torch.optim.Adam(gp.parameters(), lr=lr)
            mll = gpytorch.mlls.ExactMarginalLogLikelihood(gp.likelihood, gp)
            t0 = time.time()
            losses = []
            for i in range(n_iter):
                opt.zero_grad()
                loss = -mll(gp(xt), gp.train_targets)
                loss.backward()
                opt.step()
                losses.append(float(loss.item()))
                if (i + 1) % 25 == 0 or i == 0:
                    log(f"  [{name}] iter {i + 1:4d}/{n_iter}  loss {losses[-1]:.4f}  "
                        f"({time.time() - t0:.0f}s)")
            gp.eval(); gp.likelihood.eval()
            hist[name] = losses
        return hist

    # -- 예측 ---------------------------------------------------------------
    def predict(self, X: np.ndarray, batch: int = 4096,
                with_std: bool = True) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        """→ mu_mean, mu_std, sigma_mean, sigma_std (V). with_std=False 면 std 는 NaN."""
        assert self.mu_gp is not None and self.sigma_gp is not None
        Xs = self.scaler.transform(np.asarray(X, dtype=np.float64))
        n = len(Xs)
        out = [np.full(n, np.nan) for _ in range(4)]
        for s in range(0, n, batch):
            e = min(n, s + batch)
            xt = self._t(Xs[s:e])
            with torch.no_grad(), \
                    gpytorch.settings.skip_posterior_variances(not with_std):
                pm, ps = self.mu_gp(xt), self.sigma_gp(xt)
                out[0][s:e] = pm.mean.cpu().numpy()
                sg = np.exp(ps.mean.cpu().numpy())
                out[2][s:e] = sg
                if with_std:
                    out[1][s:e] = pm.stddev.cpu().numpy()
                    out[3][s:e] = sg * ps.stddev.cpu().numpy()
        return out[0], out[1], out[2], out[3]

    def lengthscales(self, which: str = "mu") -> np.ndarray:
        gp = self.mu_gp if which == "mu" else self.sigma_gp
        assert gp is not None
        return gp.covar_module.base_kernel.lengthscale.detach().cpu().numpy().ravel()

    # -- 저장 / 불러오기 ------------------------------------------------------
    def save(self, path: str | Path, meta: Dict[str, Any]) -> None:
        torch.save({
            "bundle_version": BUNDLE_VERSION, "sigma_model": SIGMA_MODEL,
            "mu_gp": self.mu_gp.state_dict(), "sigma_gp": self.sigma_gp.state_dict(),
            "x_train": self.x_train, "y_train": self.y_train, "y_noise": self.y_noise,
            "scaler_mean": self.scaler.mean_, "scaler_std": self.scaler.std_,
            "meta": meta,
        }, str(path))

    @classmethod
    def load(cls, path: str | Path, device: str = "cpu") -> Tuple["Surrogate", Dict[str, Any]]:
        st = torch.load(str(path), map_location=device, weights_only=False)
        if st.get("sigma_model") != SIGMA_MODEL:
            raise ValueError(f"{path}: 모델 형식이 다릅니다 ({st.get('sigma_model')})")
        s = cls(device)
        s.x_train, s.y_train, s.y_noise = st["x_train"], st["y_train"], st["y_noise"]
        s.scaler.mean_, s.scaler.std_ = st["scaler_mean"], st["scaler_std"]
        s._build()
        s.mu_gp.load_state_dict(st["mu_gp"]); s.sigma_gp.load_state_dict(st["sigma_gp"])
        for gp in (s.mu_gp, s.sigma_gp):
            gp.eval(); gp.likelihood.eval()
        return s, st["meta"]


def grouped_split(groups: np.ndarray, test_frac: float, seed: int) -> np.ndarray:
    """조건(cond_id) 단위 hold-out. 같은 조건의 모든 Vop 는 같은 쪽 (논문과 같은 방식).
    → test 여부 bool 배열."""
    rng = np.random.default_rng(seed)
    uniq = np.unique(groups)
    rng.shuffle(uniq)
    n_test = int(round(len(uniq) * test_frac))
    test = set(uniq[:n_test].tolist())
    return np.array([g in test for g in groups])
