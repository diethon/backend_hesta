import asyncio
from bleak import BleakClient

DEVICE_ADDRESS = "BE:59:E6:00:0F:73"

SERVICE_UUID = "0000fff0-0000-1000-8000-00805f9b34fb"
WRITE_UUID = "0000fff3-0000-1000-8000-00805f9b34fb"
NOTIFY_UUID = "0000fff4-0000-1000-8000-00805f9b34fb"


def notification_handler(sender, data):
    print(f"[NOTIFY] {data.hex(' ')}")


async def main():
    print("Connecting to ELK-BLEDOM...")
    print(f"Address: {DEVICE_ADDRESS}")

    async with BleakClient(DEVICE_ADDRESS) as client:

        print(f"Connected: {client.is_connected}")

        print("\n=== SERVICES ===")

        for service in client.services:
            print(f"Service: {service.uuid}")

            for characteristic in service.characteristics:
                print(
                    f"  Characteristic: {characteristic.uuid}"
                )
                print(
                    f"  Properties: {characteristic.properties}"
                )

        print("\n=== READ FFF3 ===")

        data = await client.read_gatt_char(WRITE_UUID)

        print("Raw:", data)
        print("HEX:", data.hex(" "))
        print("TEXT:", data.decode(errors="replace"))

        print("\n=== START NOTIFY FFF4 ===")

        await client.start_notify(
            NOTIFY_UUID,
            notification_handler
        )

        print("Notification started.")
        print("Waiting 10 seconds...")

        await asyncio.sleep(10)

        await client.stop_notify(NOTIFY_UUID)

        print("Notification stopped.")


asyncio.run(main())
