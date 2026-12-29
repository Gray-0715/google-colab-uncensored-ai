"""Keep the existing Windows Start pin pointed at the Muse launcher."""

if __name__ == "__main__":
    try:
        from muse_colab_launcher import main

        main()
    except Exception:
        import ctypes

        ctypes.windll.user32.MessageBoxW(
            None, "Muse Colab could not start. Check the launcher environment and try the Start pin again.",
            "Muse Colab", 0x10,
        )
        raise
