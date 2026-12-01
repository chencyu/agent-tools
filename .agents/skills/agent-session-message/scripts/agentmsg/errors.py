"""The one failure every SDK raises when a message cannot be found or delivered."""


class SendError(RuntimeError):
    pass
