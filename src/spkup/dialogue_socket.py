"""macOS WebSocket for the Read Aloud worker."""

import json
from functools import cache
from queue import Empty, SimpleQueue

import objc
from Foundation import (
    NSObject,
    NSURL,
    NSURLSession,
    NSURLSessionConfiguration,
    NSURLSessionWebSocketMessage,
)


class _SpkupNoRedirect(NSObject, protocols=[objc.protocolNamed("NSURLSessionTaskDelegate")]):
    def URLSession_task_willPerformHTTPRedirection_newRequest_completionHandler_(
        self, session, task, response, request, complete
    ):
        complete(None)


@cache
def _register_callbacks(task_class: type) -> None:
    # macOS returns a private NSURLSessionTask subclass without PyObjC block metadata.
    for selector, index, parameters in (
        (b"sendMessage:completionHandler:", 3, (b"^v", b"@")),
        (b"receiveMessageWithCompletionHandler:", 2, (b"^v", b"@", b"@")),
    ):
        block = {
            "retval": {"type": b"v"},
            "arguments": {i: {"type": t} for i, t in enumerate(parameters)},
        }
        objc.registerMetaDataForSelector(
            task_class.__name__.encode(), selector, {"arguments": {index: {"callable": block}}}
        )


class DialogueSocket:
    def __init__(self, url: str, timeout: float):
        self._timeout = timeout
        config = NSURLSessionConfiguration.ephemeralSessionConfiguration()
        config.setTimeoutIntervalForRequest_(timeout)
        self._session = NSURLSession.sessionWithConfiguration_delegate_delegateQueue_(
            config, _SpkupNoRedirect.new(), None
        )
        try:
            self._task = self._session.webSocketTaskWithURL_(NSURL.URLWithString_(url))
            _register_callbacks(type(self._task))
            self._task.resume()
        except Exception:
            self.cancel()
            raise

    def _wait(self, result: SimpleQueue):
        try:
            return result.get(timeout=self._timeout)
        except Empty:
            raise TimeoutError("WebSocket timed out") from None

    def send(self, payload: dict) -> None:
        message = NSURLSessionWebSocketMessage.alloc().initWithString_(json.dumps(payload))
        result = SimpleQueue()
        self._task.sendMessage_completionHandler_(message, lambda error: result.put(error))
        if self._wait(result) is not None:
            raise ConnectionError("WebSocket send failed")

    def receive(self) -> dict:
        result = SimpleQueue()
        self._task.receiveMessageWithCompletionHandler_(
            lambda message, error: result.put(message)
        )
        message = self._wait(result)
        if message is None:
            raise ConnectionError("WebSocket receive failed")
        return json.loads(message.string() or bytes(message.data()))

    def cancel(self) -> None:
        self._session.invalidateAndCancel()
