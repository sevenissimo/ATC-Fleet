"""Reply vectors captured read-only from AA:BB:CC:DD:EE:FF (ATC_DDEEFF, fw 5.9) on 2026-12-21."""

CFG55_REPLY = bytes.fromhex("555987100a062804a9313104b400")
NAME_REPLY = bytes.fromhex("014154435f444445454646")  # \x01 + "ATC_DDEEFF"
COMFORT_REPLY = bytes.fromhex("203408280ab80b7017")  # 21.00/26.00 C, 30.00/60.00 %
