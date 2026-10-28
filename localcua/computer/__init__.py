from localcua.computer.base import AppContext, Computer, Screenshot, StopRequested


def default_computer(max_width: int = 1280, detect_browser_url: bool = True) -> Computer:
    from localcua.system import IS_MAC

    if IS_MAC:
        from localcua.computer.macos import MacComputer

        return MacComputer(max_width=max_width, detect_browser_url=detect_browser_url)
    from localcua.computer.fake import FakeComputer

    return FakeComputer()


__all__ = ["AppContext", "Computer", "Screenshot", "StopRequested", "default_computer"]
