import gc


def release_runtime_memory() -> None:
    """
    Best-effort runtime memory cleanup.

    This handles Python GC and, when available, clears common GPU runtime
    caches used by ML stacks.
    """
    gc.collect()

    # Optional PyTorch GPU cache cleanup (if torch is installed in runtime).
    try:
        import torch  # type: ignore

        if torch.cuda.is_available():
            torch.cuda.synchronize()
            torch.cuda.empty_cache()
            torch.cuda.ipc_collect()
    except Exception:
        pass

    # Optional CuPy memory pool cleanup (if cupy is installed in runtime).
    try:
        import cupy  # type: ignore

        cupy.get_default_memory_pool().free_all_blocks()
        cupy.get_default_pinned_memory_pool().free_all_blocks()
    except Exception:
        pass


def close_onnx_session(owner: object, attr_name: str = "session") -> None:
    """
    Best-effort ONNX Runtime session release by dropping references.
    """
    try:
        session = getattr(owner, attr_name, None)
        if session is not None:
            del session
    except Exception:
        pass

    try:
        setattr(owner, attr_name, None)
    except Exception:
        pass

    release_runtime_memory()
