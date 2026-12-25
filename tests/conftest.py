import pytest

from inkless.core.transport import PrinterError
from inkless.ipp import printer as ipp_printer


class FakeDevice:
    def __init__(self):
        self.received, self.error, self.status, self.opened = [], None, None, 0

    def open_transport(self, info):
        device = self

        class Transport:
            def open(self):
                device.opened += 1
                if device.error:
                    raise PrinterError(device.error)

            def query_status(self):
                return device.status

            def write(self, data):
                device.received.append(data)

            def close(self):
                pass

        return Transport()


@pytest.fixture
def device(monkeypatch):
    device = FakeDevice()
    monkeypatch.setattr(ipp_printer, "open_transport", device.open_transport)
    monkeypatch.setattr(ipp_printer.Printer.__init__, "__defaults__", (0.02,))
    return device
