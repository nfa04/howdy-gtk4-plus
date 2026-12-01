from . import BUS_NAME

NOT_AUTHORIZED = BUS_NAME + ".Error.NotAuthorized"
INVALID_ARGS = BUS_NAME + ".Error.InvalidArgs"
HOWDY_FAILED = BUS_NAME + ".Error.HowdyFailed"
UNSUPPORTED = BUS_NAME + ".Error.Unsupported"
BUSY = BUS_NAME + ".Error.Busy"


class ServiceError(Exception):
    def __init__(self, name: str, message: str):
        super().__init__(message)
        self.name = name
        self.message = message


def not_authorized(msg: str = "Not authorized") -> ServiceError:
    return ServiceError(NOT_AUTHORIZED, msg)


def invalid_args(msg: str) -> ServiceError:
    return ServiceError(INVALID_ARGS, msg)


def howdy_failed(msg: str) -> ServiceError:
    return ServiceError(HOWDY_FAILED, msg)


def unsupported(msg: str) -> ServiceError:
    return ServiceError(UNSUPPORTED, msg)


def busy(msg: str = "Another camera operation is running") -> ServiceError:
    return ServiceError(BUSY, msg)
