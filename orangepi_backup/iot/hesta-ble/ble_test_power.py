import asyncio
from bleak import BleakClient

DEVICE_ADDRESS = "BE:59:E6:00:0F:73"

WRITE_UUID = "0000fff3-0000-1000-8000-00805f9b34fb"


class BleLedController:

    def __init__(self, address):
        self.address = address
        self.client = None

    async def connect(self):
        print("Connecting...")
        self.client = BleakClient(self.address)
        await self.client.connect()
        print("Connected:", self.client.is_connected)

    async def disconnect(self):
        if self.client and self.client.is_connected:
            await self.client.disconnect()
        print("Disconnected")

    async def send(self, command):
        print("SEND:", command.hex(" "))

        await self.client.write_gatt_char(
            WRITE_UUID,
            command,
            response=False
        )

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


async def main():

    led = BleLedController(DEVICE_ADDRESS)

    try:
        await led.connect()

        print("\nPower ON")
        await led.power_on()

        await asyncio.sleep(3)

        print("\nPower OFF")
        await led.power_off()

        await asyncio.sleep(3)

        print("\nPower ON again")
        await led.power_on()

    finally:
        await led.disconnect()


asyncio.run(main())
