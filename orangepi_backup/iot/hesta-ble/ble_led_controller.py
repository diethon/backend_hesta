import asyncio
from bleak import BleakClient


DEVICE_ADDRESS = "BE:59:E6:00:0F:73"

WRITE_UUID = "0000fff3-0000-1000-8000-00805f9b34fb"
NOTIFY_UUID = "0000fff4-0000-1000-8000-00805f9b34fb"


class BleLedController:

    def __init__(self, address):
        self.address = address
        self.client = None

    async def connect(self):

        print("Connecting to ELK-BLEDOM...")

        self.client = BleakClient(self.address)

        await self.client.connect()

        print("Connected:", self.client.is_connected)

    async def disconnect(self):

        if self.client and self.client.is_connected:
            await self.client.disconnect()

        print("Disconnected")

    async def send(self, command):

        if not self.client or not self.client.is_connected:
            raise Exception("BLE device is not connected")

        print("SEND:", command.hex(" "))

        await self.client.write_gatt_char(
            WRITE_UUID,
            command,
            response=False
        )

    # ==========================================
    # RGB
    # ==========================================

    async def set_rgb(self, r, g, b):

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
    # RED
    # ==========================================

    async def red(self):

        await self.set_rgb(255, 0, 0)

    # ==========================================
    # GREEN
    # ==========================================

    async def green(self):

        await self.set_rgb(0, 255, 0)

    # ==========================================
    # BLUE
    # ==========================================

    async def blue(self):

        await self.set_rgb(0, 0, 255)


async def main():

    led = BleLedController(DEVICE_ADDRESS)

    try:

        await led.connect()

        print("\n=== TEST RGB ===")

        await led.red()
        await asyncio.sleep(2)

        await led.green()
        await asyncio.sleep(2)

        await led.blue()
        await asyncio.sleep(2)

        await led.set_rgb(255, 255, 255)
        await asyncio.sleep(2)

    finally:

        await led.disconnect()


asyncio.run(main())
