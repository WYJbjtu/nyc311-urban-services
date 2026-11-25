"""DCP's 59 community districts (not parks/JIAs). No point-in-polygon assignment."""

BOROUGHS = ("MANHATTAN", "BRONX", "BROOKLYN", "QUEENS", "STATEN ISLAND")
DISTRICTS = {
    100 * b + n: (borough, f"{n:02} {borough}")
    for b, (borough, limit) in enumerate(zip(BOROUGHS, (12, 12, 18, 14, 3), strict=True), 1)
    for n in range(1, limit + 1)
}
BY_REPORT = {pair: code for code, pair in DISTRICTS.items()}
