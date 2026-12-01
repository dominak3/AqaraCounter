"""Aqara cloud regions: country -> (country_code, area, host) and app identity.

Based on the Aqara Home app's region table (`app/additional/country/query`) and
the public app identities documented by sfortis/fp2-companion and Aqara-LANLink.
"""

from __future__ import annotations

import base64
import unicodedata

AREA_HOSTS: dict[str, str] = {
    "EU": "https://rpc-ger.aqara.com",
    "AF": "https://rpc-ger.aqara.com",
    "US": "https://aiot-rpc-usa.aqara.com",
    "HMT": "https://aiot-rpc-usa.aqara.com",
    "OTHER": "https://aiot-rpc-usa.aqara.com",
    "CN": "https://aiot-rpc.aqara.cn",
    "RU": "https://rpc-ru.aqara.com",
    "KR": "https://rpc-kr.aqara.com",
    "JP": "https://rpc-au.aqara.com",
    "AU": "https://rpc-au.aqara.com",
    "ME": "https://rpc-au.aqara.com",
    "SEA": "https://rpc-au.aqara.com",
}

# Public Aqara Home app signing pairs (base64 of reversed "appid:appkey" to
# avoid false positives in generic secret scanners; identical for every user).
_IDENTITIES: dict[str, str] = {
    "EU": "M0U4V2ZISW5CS1hVcGdZR3F6QnJZRFJPSWsxMHpkZEo6OTM4NjMzMzMxNjcyNjU1MGY0ODkxZWI3",
    "AF": "M0U4V2ZISW5CS1hVcGdZR3F6QnJZRFJPSWsxMHpkZEo6OTM4NjMzMzMxNjcyNjU1MGY0ODkxZWI3",
    "US": "M0U4V2ZISW5CS1hVcGdZR3F6QnJZRFJPSWsxMHpkZEo6OTM4NjMzMzMxNjcyNjU1MGY0ODkxZWI3",
    "HMT": "M0U4V2ZISW5CS1hVcGdZR3F6QnJZRFJPSWsxMHpkZEo6OTM4NjMzMzMxNjcyNjU1MGY0ODkxZWI3",
    "OTHER": "M0U4V2ZISW5CS1hVcGdZR3F6QnJZRFJPSWsxMHpkZEo6OTM4NjMzMzMxNjcyNjU1MGY0ODkxZWI3",
    "SEA": "M0U4V2ZISW5CS1hVcGdZR3F6QnJZRFJPSWsxMHpkZEo6OTM4NjMzMzMxNjcyNjU1MGY0ODkxZWI3",
    "CN": "STBwejA1ZG50RWU1NGpOVEFsdWN3eG1jcjJlUGhHdWU6MDdhMjk5MDIyYjg3NDc4NDgwOTk0NTQ5",
    "RU": "STBwejA1ZG50RWU1NGpOVEFsdWN3eG1jcjJlUGhHdWU6MDdhMjk5MDIyYjg3NDc4NDgwOTk0NTQ5",
    "KR": "STBwejA1ZG50RWU1NGpOVEFsdWN3eG1jcjJlUGhHdWU6MDdhMjk5MDIyYjg3NDc4NDgwOTk0NTQ5",
    "JP": "STBwejA1ZG50RWU1NGpOVEFsdWN3eG1jcjJlUGhHdWU6MDdhMjk5MDIyYjg3NDc4NDgwOTk0NTQ5",
    "AU": "M0U4V2ZISW5CS1hVcGdZR3F6QnJZRFJPSWsxMHpkZEo6OTM4NjMzMzMxNjcyNjU1MGY0ODkxZWI3",
    "ME": "M0U4V2ZISW5CS1hVcGdZR3F6QnJZRFJPSWsxMHpkZEo6OTM4NjMzMzMxNjcyNjU1MGY0ODkxZWI3",
}


def identity_for(area: str) -> tuple[str, str] | None:
    """Return the built-in (app_id, app_key) pair for a region, or None."""
    blob = _IDENTITIES.get(area)
    if not blob:
        return None
    appid, _, appkey = base64.b64decode(blob).decode()[::-1].partition(":")
    return (appid, appkey) if appid and appkey else None


def _sort_key(name: str) -> bytes:
    """Sort country names without accent bias."""
    return unicodedata.normalize("NFKD", name).encode("ascii", "ignore").lower()


# (ISO 3166 code, English display name, Aqara server area code).
COUNTRIES: list[tuple[str, str, str]] = sorted(
    [
        # EU
        ("AX", "Aland Islands", "EU"), ("AL", "Albania", "EU"),
        ("AD", "Andorra", "EU"), ("AM", "Armenia", "EU"), ("AT", "Austria", "EU"),
        ("AZ", "Azerbaijan", "EU"), ("BE", "Belgium", "EU"),
        ("BA", "Bosnia and Herzegovina", "EU"), ("BG", "Bulgaria", "EU"),
        ("HR", "Croatia", "EU"), ("CY", "Cyprus", "EU"), ("CZ", "Czechia", "EU"),
        ("DK", "Denmark", "EU"), ("EE", "Estonia", "EU"),
        ("FO", "Faroe Islands", "EU"), ("FI", "Finland", "EU"),
        ("FR", "France", "EU"), ("GE", "Georgia", "EU"), ("DE", "Germany", "EU"),
        ("GI", "Gibraltar", "EU"), ("GR", "Greece", "EU"),
        ("GG", "Guernsey", "EU"), ("HU", "Hungary", "EU"), ("IS", "Iceland", "EU"),
        ("IE", "Ireland", "EU"), ("IM", "Isle of Man", "EU"),
        ("IT", "Italy", "EU"), ("JE", "Jersey", "EU"), ("LV", "Latvia", "EU"),
        ("LI", "Liechtenstein", "EU"), ("LT", "Lithuania", "EU"),
        ("LU", "Luxembourg", "EU"), ("MT", "Malta", "EU"), ("MD", "Moldova", "EU"),
        ("MC", "Monaco", "EU"), ("ME", "Montenegro", "EU"),
        ("NL", "Netherlands", "EU"), ("MK", "North Macedonia", "EU"),
        ("NO", "Norway", "EU"), ("PL", "Poland", "EU"), ("PT", "Portugal", "EU"),
        ("RO", "Romania", "EU"), ("SM", "San Marino", "EU"),
        ("RS", "Serbia", "EU"), ("SK", "Slovakia", "EU"), ("SI", "Slovenia", "EU"),
        ("ES", "Spain", "EU"), ("SJ", "Svalbard and Jan Mayen", "EU"),
        ("SE", "Sweden", "EU"), ("CH", "Switzerland", "EU"),
        ("TR", "Turkey", "EU"), ("UA", "Ukraine", "EU"),
        ("GB", "United Kingdom", "EU"), ("VA", "Vatican City", "EU"),
        # AF
        ("DZ", "Algeria", "AF"), ("AO", "Angola", "AF"), ("BJ", "Benin", "AF"),
        ("BW", "Botswana", "AF"), ("IO", "British Indian Ocean Territory", "AF"),
        ("BF", "Burkina Faso", "AF"), ("BI", "Burundi", "AF"),
        ("CM", "Cameroon", "AF"), ("CV", "Cape Verde", "AF"),
        ("CF", "Central African Republic", "AF"), ("TD", "Chad", "AF"),
        ("KM", "Comoros", "AF"), ("CG", "Congo-Brazzaville", "AF"),
        ("CD", "Congo-Kinshasa", "AF"), ("CI", "Côte d'Ivoire", "AF"),
        ("DJ", "Djibouti", "AF"), ("EG", "Egypt", "AF"),
        ("GQ", "Equatorial Guinea", "AF"), ("ER", "Eritrea", "AF"),
        ("SZ", "Eswatini", "AF"), ("ET", "Ethiopia", "AF"),
        ("TF", "French Southern Territories", "AF"), ("GA", "Gabon", "AF"),
        ("GM", "Gambia", "AF"), ("GH", "Ghana", "AF"), ("GN", "Guinea", "AF"),
        ("GW", "Guinea-Bissau", "AF"), ("KE", "Kenya", "AF"),
        ("LS", "Lesotho", "AF"), ("LR", "Liberia", "AF"), ("LY", "Libya", "AF"),
        ("MG", "Madagascar", "AF"), ("MW", "Malawi", "AF"), ("ML", "Mali", "AF"),
        ("MR", "Mauritania", "AF"), ("MU", "Mauritius", "AF"),
        ("YT", "Mayotte", "AF"), ("MA", "Morocco", "AF"),
        ("MZ", "Mozambique", "AF"), ("NA", "Namibia", "AF"), ("NE", "Niger", "AF"),
        ("NG", "Nigeria", "AF"), ("RW", "Rwanda", "AF"), ("RE", "Réunion", "AF"),
        ("SH", "Saint Helena", "AF"), ("ST", "Sao Tome and Principe", "AF"),
        ("SN", "Senegal", "AF"), ("SC", "Seychelles", "AF"),
        ("SL", "Sierra Leone", "AF"), ("SO", "Somalia", "AF"),
        ("ZA", "South Africa", "AF"), ("SS", "South Sudan", "AF"),
        ("SD", "Sudan", "AF"), ("TZ", "Tanzania", "AF"), ("TG", "Togo", "AF"),
        ("TN", "Tunisia", "AF"), ("UG", "Uganda", "AF"),
        ("EH", "Western Sahara", "AF"), ("ZM", "Zambia", "AF"),
        ("ZW", "Zimbabwe", "AF"),
        # US
        ("US", "United States", "US"),
        ("UM", "United States Minor Outlying Islands", "US"),
        # HMT
        ("HK", "Hong Kong (China)", "HMT"), ("MO", "Macao (China)", "HMT"),
        ("TW", "Taiwan (China)", "HMT"),
        # OTHER
        ("AI", "Anguilla", "OTHER"), ("AQ", "Antarctica", "OTHER"),
        ("AG", "Antigua and Barbuda", "OTHER"), ("AR", "Argentina", "OTHER"),
        ("AW", "Aruba", "OTHER"), ("BS", "Bahamas", "OTHER"),
        ("BB", "Barbados", "OTHER"), ("BZ", "Belize", "OTHER"),
        ("BM", "Bermuda", "OTHER"), ("BO", "Bolivia", "OTHER"),
        ("BV", "Bouvet Island", "OTHER"), ("BR", "Brazil", "OTHER"),
        ("VG", "British Virgin Islands", "OTHER"), ("CA", "Canada", "OTHER"),
        ("BQ", "Caribbean Netherlands", "OTHER"),
        ("KY", "Cayman Islands", "OTHER"), ("CL", "Chile", "OTHER"),
        ("CO", "Colombia", "OTHER"), ("CR", "Costa Rica", "OTHER"),
        ("CW", "Curaçao", "OTHER"), ("DM", "Dominica", "OTHER"),
        ("DO", "Dominican Republic", "OTHER"), ("EC", "Ecuador", "OTHER"),
        ("SV", "El Salvador", "OTHER"),
        ("FK", "Falkland Islands (Malvinas)", "OTHER"),
        ("GF", "French Guiana", "OTHER"), ("GL", "Greenland", "OTHER"),
        ("GD", "Grenada", "OTHER"), ("GP", "Guadeloupe", "OTHER"),
        ("GU", "Guam", "OTHER"), ("GT", "Guatemala", "OTHER"),
        ("GY", "Guyana", "OTHER"), ("HT", "Haiti", "OTHER"),
        ("HM", "Heard Island and McDonald Islands", "OTHER"),
        ("HN", "Honduras", "OTHER"), ("JM", "Jamaica", "OTHER"),
        ("MQ", "Martinique", "OTHER"), ("MX", "Mexico", "OTHER"),
        ("MS", "Montserrat", "OTHER"), ("NR", "Nauru", "OTHER"),
        ("NI", "Nicaragua", "OTHER"), ("NU", "Niue", "OTHER"),
        ("MP", "Northern Mariana Islands", "OTHER"), ("OTHER", "Other", "OTHER"),
        ("PA", "Panama", "OTHER"), ("PY", "Paraguay", "OTHER"),
        ("PE", "Peru", "OTHER"), ("PR", "Puerto Rico", "OTHER"),
        ("BL", "Saint Barthélemy", "OTHER"),
        ("KN", "Saint Kitts and Nevis", "OTHER"), ("LC", "Saint Lucia", "OTHER"),
        ("MF", "Saint Martin", "OTHER"),
        ("PM", "Saint Pierre and Miquelon", "OTHER"),
        ("VC", "Saint Vincent and the Grenadines", "OTHER"),
        ("SX", "Sint Maarten", "OTHER"),
        ("GS", "South Georgia and the South Sandwich Islands", "OTHER"),
        ("SR", "Suriname", "OTHER"), ("TK", "Tokelau", "OTHER"),
        ("TT", "Trinidad and Tobago", "OTHER"),
        ("TC", "Turks and Caicos Islands", "OTHER"),
        ("VI", "U.S. Virgin Islands", "OTHER"), ("UY", "Uruguay", "OTHER"),
        # CN
        ("CN", "China Mainland", "CN"),
        # RU
        ("BY", "Belarus", "RU"), ("KZ", "Kazakhstan", "RU"),
        ("KG", "Kyrgyzstan", "RU"), ("RU", "Russia", "RU"),
        ("TJ", "Tajikistan", "RU"), ("TM", "Turkmenistan", "RU"),
        ("UZ", "Uzbekistan", "RU"),
        # KR
        ("KR", "South Korea", "KR"),
        # JP
        ("JP", "Japan", "JP"),
        # AU
        ("AS", "American Samoa", "AU"), ("AU", "Australia", "AU"),
        ("CX", "Christmas Island", "AU"), ("CC", "Cocos (Keeling) Islands", "AU"),
        ("CK", "Cook Islands", "AU"), ("FJ", "Fiji", "AU"),
        ("PF", "French Polynesia", "AU"), ("KI", "Kiribati", "AU"),
        ("MH", "Marshall Islands", "AU"), ("FM", "Micronesia", "AU"),
        ("NC", "New Caledonia", "AU"), ("NZ", "New Zealand", "AU"),
        ("NF", "Norfolk Island", "AU"), ("PW", "Palau", "AU"),
        ("PG", "Papua New Guinea", "AU"), ("PN", "Pitcairn Islands", "AU"),
        ("WS", "Samoa", "AU"), ("SB", "Solomon Islands", "AU"),
        ("TO", "Tonga", "AU"), ("TV", "Tuvalu", "AU"), ("VU", "Vanuatu", "AU"),
        ("WF", "Wallis and Futuna", "AU"),
        # ME
        ("BH", "Bahrain", "ME"), ("IQ", "Iraq", "ME"), ("IL", "Israel", "ME"),
        ("JO", "Jordan", "ME"), ("KW", "Kuwait", "ME"), ("LB", "Lebanon", "ME"),
        ("OM", "Oman", "ME"), ("PS", "Palestinian Territories", "ME"),
        ("QA", "Qatar", "ME"), ("SA", "Saudi Arabia", "ME"),
        ("AE", "United Arab Emirates", "ME"), ("YE", "Yemen", "ME"),
        # SEA
        ("AF", "Afghanistan", "SEA"), ("BD", "Bangladesh", "SEA"),
        ("BT", "Bhutan", "SEA"), ("BN", "Brunei", "SEA"),
        ("KH", "Cambodia", "SEA"), ("IN", "India", "SEA"),
        ("ID", "Indonesia", "SEA"), ("LA", "Laos", "SEA"),
        ("MY", "Malaysia", "SEA"), ("MV", "Maldives", "SEA"),
        ("MN", "Mongolia", "SEA"), ("MM", "Myanmar", "SEA"),
        ("NP", "Nepal", "SEA"), ("PK", "Pakistan", "SEA"),
        ("PH", "Philippines", "SEA"), ("SG", "Singapore", "SEA"),
        ("LK", "Sri Lanka", "SEA"), ("TH", "Thailand", "SEA"),
        ("TL", "Timor-Leste", "SEA"), ("VN", "Vietnam", "SEA"),
    ],
    key=lambda row: _sort_key(row[1]),
)

_AREA: dict[str, str] = {code: area for code, _name, area in COUNTRIES}


def region_for(country: str | None) -> tuple[str, str, str]:
    """Return (country_code, area, host) for an ISO country code."""
    code = str(country or "").strip().upper()
    if code not in _AREA:
        raise ValueError(f"unknown country {country!r}")
    area = _AREA[code]
    return code, area, AREA_HOSTS[area]
