"""Pinned Hugging Face artifacts (size and SHA-256)."""

MODEL = "Aratako/Irodori-TTS-v5-Small-MF"
REVISION = "add78d8687cf8b99808ca79adf2212e1c3ee2aa6"
FILES = {
    (MODEL, REVISION): {
        "model.safetensors": (4776804970, "0672748d5bde94c2a177e94a8cc78a3bdb1cc29ec518f57bf48cbd295a308b8f"),
        "tokenizer/tokenizer.json": (6721090, "49db3a9c8fd42d33e573900414a3533867ba50119853cea8efeca9c451b2d785"),
        "tokenizer/tokenizer_config.json": (928, "f099107fde98d0c2d77a759f0f0212ae941ae2c55251be1f95147e0d0a9dc877"),
    },
    ("Aratako/Semantic-DACVAE-Japanese-32dim", "47376ee24834d7a05a48ebabfe3cde29b3c5e214"): {
        "weights.pth": (429620065, "db120339c5ee7eca1912cdf29bc612b947a0808e69c3cebfb4936b45a762c1d5"),
    },
    ("sony/silentcipher", "a1c4d021905e0dc5b24be5f68db5fc4dba410ee1"): {
        "44_1_khz/73999_iteration/dec_c.ckpt": (2008794, "c23b57635172b2fbd3a8531d15ba76b5885a10d0fe902ccb823c521c56041b33"),
        "44_1_khz/73999_iteration/dec_m_0.ckpt": (9554818, "829540c058270d29788f05294894d45bf436e44add0e1099422242ebb94b7088"),
        "44_1_khz/73999_iteration/enc_c.ckpt": (184765, "ff64f80d2391fdfc888e4103c499be4a2c958e59626587a1eab6db93204814c7"),
        "44_1_khz/73999_iteration/hparams.yaml": (1474, "27735fd4db0c00c29fef7af872ad1e5efe854e48d530a86c75beac2b87f09ce3"),
    },
}
