"""The 22 parties on INEC's register (https://www.inecnigeria.org/parties, read December 2026), one list for every reader. NDP and YP have no other home in the code."""
NAMES = {
    "A": ("Accord Party", "Accord"), "AA": ("Action Alliance",), "AAC": ("African Action Congress",), "ADC": ("African Democratic Congress",),
    "ADP": ("Action Democratic Party",), "APC": ("All Progressives Congress", "All Progressive Congress"), "APGA": ("All Progressives Grand Alliance", "All Progressive Grand Alliance"),
    "APM": ("Allied Peoples Movement", "Allied People's Movement"), "APP": ("Action Peoples Party",), "BP": ("Boot Party",), "DLA": ("Democratic Leadership Alliance",),
    "LP": ("Labour Party",), "NDC": ("Nigeria Democratic Congress",), "NDP": ("National Democratic Party",), "NNPP": ("New Nigeria Peoples Party", "New Nigeria People's Party"),
    "NRM": ("National Rescue Movement",), "PDP": ("Peoples Democratic Party", "People's Democratic Party"), "PRP": ("Peoples Redemption Party", "People's Redemption Party"),
    "SDP": ("Social Democratic Party",), "YP": ("Youth Party",), "YPP": ("Young Progressives Party", "Young Progressive Party"), "ZLP": ("Zenith Labour Party",)}
ALL = tuple(sorted(NAMES))
