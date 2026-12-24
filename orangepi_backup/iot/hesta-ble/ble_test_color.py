import asyncio
from bleak import BleakClient

DEVICE_ADDRESS = "BE:59:E6:00:0F:73"

WRITE_UUID = "0000fff3-0000-1000-8000-00805f9b34fb"
NOTIFY_UUID = "0000fff4-0000-1000-8000-00805f9b34fb"


def notification_handler(sender, data):
    print(f"[NOTIFY] {data.hex(' ')}")


async def main():

    print("Connecting to ELK-BLEDOM...")

    async with BleakClient(DEVICE_ADDRESS) as client:

        print("Connected:", client.is_connected)

        # Subscribe notification
        await client.start_notify(
            NOTIFY_UUID,
            notification_handler
        )

        # ==========================================
        # SET RED
        # 7E 07 05 03 FF 00 00 10 EF
        # ==========================================

        command = bytes([
            0x7E,
            0x07,
            0x05,
            0x03,
            0xFF,
            0x00,
            0x00,
            0x10,
            0xEF
        ])

        print("Sending:")
        print(command.hex(" "))

        await client.write_gatt_char(
            WRITE_UUID,
            command,
            response=False
        )

        print("Command sent.")

        await asyncio.sleep(5)

        await client.stop_notify(NOTIFY_UUID)


asyncio.run(main())
