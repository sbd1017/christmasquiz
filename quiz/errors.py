class QuizError(Exception):
    """A request the quiz refuses. The message is shown to the user as it is."""
    status = 400


class Forbidden(QuizError):
    status = 403


class NotFound(QuizError):
    status = 404


class Conflict(QuizError):
    status = 409
