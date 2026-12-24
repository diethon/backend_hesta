import asyncio
from bleak import BleakClient


DEVICE_ADDRESS = "BE:59:E6:00:0F:73"

WRITE_UUID = "0000fff3-0000-1000-8000-00805f9b34fb"


class BleLedController:

    def __init__(self, address):
        self.address = address
        self.client = None

    async def connect(self):

        print(f"[BLE] Connecting to {self.address}...")

        self.client = BleakClient(self.address)

        await self.client.connect()

        print(
            f"[BLE] Connected: "
            f"{self.client.is_connected}"
        )

    async def disconnect(self):

        if self.client and self.client.is_connected:
            await self.client.disconnect()

        print("[BLE] Disconnected")

    async def send(self, command):

        if not self.client or not self.client.is_connected:
            raise Exception("BLE device is not connected")

        print(
            "[BLE] SEND:",
            command.hex(" ")
        )

        await self.client.write_gatt_char(
            WRITE_UUID,
            command,
            response=False
        )

    # ==========================================
    # POWER
    # ==========================================

    async def power_on(self):

        command = bytes([
            0x7E,
            0x04,
            0x04,
            0xF0,
            0x00,
            0x01,
            0xFF,
            0x00,
            0xEF
        ])

        await self.send(command)

    async def power_off(self):

        command = bytes([
            0x7E,
            0x04,
            0x04,
            0x00,
            0x00,
            0x00,
            0xFF,
            0x00,
            0xEF
        ])

        await self.send(command)

    # ==========================================
    # RGB
    # ==========================================

    async def set_rgb(self, r, g, b):

        r = max(0, min(255, int(r)))
        g = max(0, min(255, int(g)))
        b = max(0, min(255, int(b)))

        command = bytes([
            0x7E,
            0x07,
            0x05,
            0x03,
            r,
            g,
            b,
            0x10,
            0xEF
        ])

        await self.send(command)

    # ==========================================
    # BRIGHTNESS
    # ==========================================

    async def set_brightness(self, brightness):

        brightness = max(
            0,
            min(100, int(brightness))
        )

        command = bytes([
            0x7E,
            0x04,
            0x01,
            brightness,
            0x01,
            0xFF,
            0xFF,
            0x00,
            0xEF
        ])

        await self.send(command)
