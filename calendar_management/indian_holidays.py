"""
calendar_management/indian_holidays.py
======================================
Statutory Indian National Holidays (fixed annual dates) and region-verified
Indian Festival Holiday reference data for ASM Institution (Pune / Maharashtra).

Important Policy Rules:
- Fixed Constitutional National Holidays (26 January, 15 August, 2 October)
  hold exact Gregorian dates in every calendar year.
- Lunar/lunisolar Indian festival dates vary each year and MUST be verified
  for the target year before proposing. Years outside VERIFIED_FESTIVAL_YEARS
  return no guessed dates.
- Festival suggestions load strictly in `PROPOSED` status and NEVER become
  official ASM institutional holidays unless reviewed and approved by the HOD.
"""

from __future__ import annotations

from datetime import date


NATIONAL_HOLIDAYS_SPEC = [
    {
        'month': 1,
        'day': 26,
        'name': 'Republic Day',
        'category': 'NATIONAL',
        'description': (
            'Republic Day commemorates the adoption of the Constitution of India '
            'on 26 January 1950 and is observed as an official National Holiday.'
        ),
        'verification_source': 'Constitutional National Holiday (Govt. of India)',
    },
    {
        'month': 8,
        'day': 15,
        'name': 'Independence Day',
        'category': 'NATIONAL',
        'description': (
            'Independence Day celebrates India achieving sovereignty and freedom '
            'on 15 August 1947 and is observed as an official National Holiday.'
        ),
        'verification_source': 'Constitutional National Holiday (Govt. of India)',
    },
    {
        'month': 10,
        'day': 2,
        'name': 'Gandhi Jayanti',
        'category': 'NATIONAL',
        'description': (
            'Gandhi Jayanti marks the birth anniversary of Mahatma Gandhi, Father of '
            'the Nation, and is observed as an official National Holiday across India.'
        ),
        'verification_source': 'Constitutional National Holiday (Govt. of India)',
    },
]


# Verified festival calendar dates by year for India / Maharashtra (ASM Institution).
# Only verified years are listed so unverified lunar dates are never fabricated.
_VERIFIED_INDIAN_FESTIVALS: dict[int, list[dict]] = {
    2025: [
        ('2025-01-14', 'Makar Sankranti', 'Harvest festival celebrated across Maharashtra and India marking the sun entering Makara zodiac.'),
        ('2025-02-26', 'Maha Shivratri', 'Major Hindu festival dedicated to Lord Shiva, observed with fasting and night vigil.'),
        ('2025-03-14', 'Holi (Dhulivandan)', 'Festival of colours celebrating the triumph of good over evil and the arrival of spring.'),
        ('2025-03-31', 'Eid-ul-Fitr', 'Festival marking the end of Ramadan; subject to moon sighting and HOD institutional confirmation.'),
        ('2025-04-06', 'Ram Navami', 'Celebrates the birth of Lord Rama; observed across India (falls on Sunday in 2025).'),
        ('2025-04-10', 'Mahavir Jayanti', 'Birth anniversary of Lord Mahavira, the 24th Tirthankara of Jainism.'),
        ('2025-04-18', 'Good Friday', 'Christian observance commemorating the crucifixion of Jesus Christ.'),
        ('2025-05-12', 'Buddha Purnima', 'Commemorates the birth, enlightenment, and Mahaparinirvana of Gautama Buddha.'),
        ('2025-06-07', 'Eid-ul-Adha (Bakrid)', 'Islamic festival of sacrifice; subject to moon sighting and HOD institutional confirmation.'),
        ('2025-07-06', 'Muharram', 'Islamic New Year observance (Ashura); subject to moon sighting (falls on Sunday in 2025).'),
        ('2025-08-09', 'Raksha Bandhan', 'Traditional festival celebrating the bond of protection and affection between siblings.'),
        ('2025-08-16', 'Janmashtami', 'Celebrates the birth of Lord Krishna with devotional gatherings and Dahi Handi.'),
        ('2025-08-27', 'Ganesh Chaturthi', 'Major Maharashtra festival celebrating the arrival of Lord Ganesha.'),
        ('2025-10-20', 'Diwali (Laxmi Pujan)', 'Festival of lights celebrating prosperity and renewal.'),
        ('2025-11-05', 'Guru Nanak Jayanti', 'Birth anniversary of Guru Nanak Dev Ji, founder of Sikhism.'),
        ('2025-12-25', 'Christmas', 'Annual Christian festival celebrating the birth of Jesus Christ.'),
    ],
    2026: [
        ('2026-01-14', 'Makar Sankranti', 'Harvest festival celebrated in Maharashtra with tilgul sweets as the sun transitions northward.'),
        ('2026-02-15', 'Maha Shivratri', 'Major Hindu festival honoring Lord Shiva (coincides with Sunday Weekly Holiday in 2026).'),
        ('2026-03-04', 'Holi (Dhulivandan)', 'Festival of colours celebrating spring and community harmony. Subject to HOD holiday approval.'),
        ('2026-03-21', 'Eid-ul-Fitr', 'Celebration concluding the holy month of Ramadan; regional date subject to moon sighting and HOD approval.'),
        ('2026-03-26', 'Ram Navami', 'Celebrates the birth anniversary of Lord Rama. ASM holiday observance is subject to HOD approval.'),
        ('2026-03-31', 'Mahavir Jayanti', 'Jain observance commemorating the birth of Bhagwan Mahavir. Subject to HOD approval.'),
        ('2026-04-03', 'Good Friday', 'Solemn Christian observance before Easter Sunday. Subject to HOD approval.'),
        ('2026-05-01', 'Buddha Purnima', 'Marks the birth and enlightenment of Gautama Buddha. Subject to HOD approval.'),
        ('2026-05-27', 'Eid-ul-Adha (Bakrid)', 'Festival of sacrifice; regional date subject to moon sighting and HOD approval.'),
        ('2026-06-26', 'Muharram', 'Observance of Ashura; regional date subject to moon sighting and HOD approval.'),
        ('2026-08-28', 'Raksha Bandhan', 'Celebrates sibling bonds across India. ASM holiday status is subject to HOD approval.'),
        ('2026-09-04', 'Janmashtami', 'Celebration of Lord Krishna’s birth (Gokul Ashtami). Subject to HOD approval.'),
        ('2026-09-14', 'Ganesh Chaturthi', 'Major Maharashtra festival inaugurating Ganeshotsav. Subject to HOD approval.'),
        ('2026-10-20', 'Dussehra (Vijayadashami)', 'Celebrates the victory of dharma and marks the conclusion of Navratri. Subject to HOD approval.'),
        ('2026-11-08', 'Diwali (Laxmi Pujan)', 'Festival of lights celebrating hope and prosperity (coincides with Sunday Weekly Holiday in 2026).'),
        ('2026-11-24', 'Guru Nanak Jayanti', 'Birth anniversary of Guru Nanak Dev Ji (Gurpurab). Subject to HOD approval.'),
        ('2026-12-25', 'Christmas', 'Annual festival celebrating the birth of Jesus Christ on 25 December. Subject to HOD approval.'),
    ],
    2027: [
        ('2027-01-14', 'Makar Sankranti', 'Harvest festival celebrated across Maharashtra and India. Subject to HOD approval.'),
        ('2027-03-06', 'Maha Shivratri', 'Major festival dedicated to Lord Shiva. Subject to HOD approval.'),
        ('2027-03-10', 'Eid-ul-Fitr', 'Celebration marking the end of Ramadan; subject to moon sighting and HOD approval.'),
        ('2027-03-22', 'Holi (Dhulivandan)', 'Festival of colours welcoming spring. Subject to HOD approval.'),
        ('2027-03-26', 'Good Friday', 'Christian observance commemorating the crucifixion of Jesus Christ. Subject to HOD approval.'),
        ('2027-04-15', 'Ram Navami', 'Birth anniversary celebration of Lord Rama. Subject to HOD approval.'),
        ('2027-04-19', 'Mahavir Jayanti', 'Birth anniversary of Lord Mahavira. Subject to HOD approval.'),
        ('2027-05-17', 'Eid-ul-Adha (Bakrid)', 'Islamic festival of sacrifice; subject to moon sighting and HOD approval.'),
        ('2027-05-20', 'Buddha Purnima', 'Sacred day marking the birth and enlightenment of Gautama Buddha. Subject to HOD approval.'),
        ('2027-06-16', 'Muharram', 'Observance of Ashura; subject to moon sighting and HOD approval.'),
        ('2027-08-17', 'Raksha Bandhan', 'Traditional festival honoring sibling affection. Subject to HOD approval.'),
        ('2027-08-25', 'Janmashtami', 'Festival celebrating the birth of Lord Krishna. Subject to HOD approval.'),
        ('2027-09-04', 'Ganesh Chaturthi', 'Major Maharashtra festival celebrating Lord Ganesha. Subject to HOD approval.'),
        ('2027-10-10', 'Dussehra (Vijayadashami)', 'Celebrates Vijayadashami (coincides with Sunday Weekly Holiday in 2027).'),
        ('2027-10-29', 'Diwali (Laxmi Pujan)', 'Festival of lights widely celebrated across India. Subject to HOD approval.'),
        ('2027-11-14', 'Guru Nanak Jayanti', 'Birth anniversary of Guru Nanak Dev Ji (coincides with Sunday in 2027).'),
        ('2027-12-25', 'Christmas', 'Annual festival on 25 December celebrating the birth of Jesus Christ. Subject to HOD approval.'),
    ],
}

VERIFIED_FESTIVAL_YEARS = sorted(_VERIFIED_INDIAN_FESTIVALS.keys())


def get_national_holidays_for_year(year: int) -> list[dict]:
    """Returns exact fixed-date National Holidays for the given calendar year."""
    out = []
    for spec in NATIONAL_HOLIDAYS_SPEC:
        d = date(year, spec['month'], spec['day'])
        out.append({
            'date': d,
            'name': spec['name'],
            'category': spec['category'],
            'description': spec['description'],
            'verification_source': spec['verification_source'],
        })
    return out


def get_verified_indian_festivals_for_year(year: int) -> list[dict]:
    """
    Returns verified festival holiday suggestions for `year`, or an empty list
    if lunar dates for that year have not yet been verified.
    """
    rows = _VERIFIED_INDIAN_FESTIVALS.get(year, [])
    out = []
    for iso_str, name, desc in rows:
        d = date.fromisoformat(iso_str)
        out.append({
            'date': d,
            'name': name,
            'category': 'FESTIVAL',
            'description': desc,
            'verification_source': f'Verified India / Maharashtra Festival Reference ({year})',
        })
    return out
