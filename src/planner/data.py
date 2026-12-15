"""Static data: place kinds (OpenStreetMap tag filters + typical cost/duration), Photon search
terms, and a small curated list of well-known places for a few cities.

Costs are per-person estimates in INR: OpenStreetMap has no prices, so the app labels them as estimates.
"""

INTEREST_CATEGORIES = [
    "food", "coffee", "music", "walks", "nature", "art", "culture_history",
    "books", "shopping", "movies", "games", "nightlife", "spiritual",
]

CONSTRAINT_KEYS = [
    "vegetarian", "vegan", "avoid_crowds", "no_alcohol", "wheelchair", "kid_friendly", "avoid_long_travel",
]


def _k(q, interests, cost, dur, label, **flags):
    return {"q": q, "interests": interests, "cost": cost, "dur": dur, "label": label, **flags}


KINDS = {
    "park": _k('["leisure"~"^(park|garden)$"]', ["walks", "nature"], 0, 50, "Park / garden", outdoor=True, relax=True),
    "nature": _k('["leisure"="nature_reserve"]', ["walks", "nature"], 0, 75, "Nature reserve", outdoor=True, relax=True),
    "lake": _k('["natural"="water"]["water"~"^(lake|reservoir|pond)$"]', ["walks", "nature"], 0, 40, "Lake", outdoor=True, relax=True),
    "viewpoint": _k('["tourism"="viewpoint"]', ["walks", "nature"], 0, 30, "Viewpoint", outdoor=True, relax=True),
    "museum": _k('["tourism"="museum"]', ["art", "culture_history"], 100, 75, "Museum"),
    "gallery": _k('["tourism"="gallery"]', ["art"], 0, 45, "Art gallery", relax=True),
    "arts_centre": _k('["amenity"="arts_centre"]', ["art", "music"], 200, 75, "Arts centre"),
    "theatre": _k('["amenity"="theatre"]', ["art", "music"], 500, 120, "Theatre"),
    "music_venue": _k('["amenity"="music_venue"]', ["music", "nightlife"], 600, 90, "Live music venue"),
    "live_bar": _k('["amenity"~"^(bar|pub|biergarten)$"]["live_music"="yes"]', ["music", "nightlife"], 900, 90, "Bar with live music", alcohol=True),
    "music_shop": _k('["shop"~"^(music|musical_instrument)$"]', ["music"], 0, 30, "Music store", relax=True),
    "bookshop": _k('["shop"="books"]', ["books"], 0, 40, "Bookshop", relax=True),
    "library": _k('["amenity"="library"]', ["books"], 0, 60, "Library", relax=True),
    "cinema": _k('["amenity"="cinema"]', ["movies"], 350, 150, "Cinema"),
    "historic": _k('["historic"~"^(monument|fort|castle|memorial|ruins|archaeological_site|tomb)$"]', ["culture_history", "walks"], 50, 60, "Historic site", outdoor=True),
    "attraction": _k('["tourism"="attraction"]', ["culture_history", "walks"], 50, 60, "Attraction", crowd=True),
    "mall": _k('["shop"="mall"]', ["shopping", "movies"], 0, 60, "Mall", crowd=True),
    "market": _k('["amenity"="marketplace"]', ["shopping", "food"], 0, 45, "Market", crowd=True, outdoor=True),
    "games": _k('["leisure"~"^(bowling_alley|amusement_arcade|escape_game)$"]', ["games"], 600, 75, "Games / bowling"),
    "worship": _k('["amenity"="place_of_worship"]["wikidata"]', ["spiritual", "culture_history"], 0, 40, "Place of worship", relax=True),
    "pub": _k('["amenity"~"^(pub|bar)$"]', ["nightlife"], 1000, 90, "Pub / bar", alcohol=True),
}

FOOD_KINDS = {
    "cafe": _k('["amenity"="cafe"]', ["coffee", "food"], 350, 45, "Café"),
    "restaurant": _k('["amenity"="restaurant"]', ["food"], 600, 70, "Restaurant"),
    "fast_food": _k('["amenity"="fast_food"]', ["food"], 250, 30, "Quick eats"),
    "dessert": _k('["amenity"="ice_cream"]', ["food"], 150, 20, "Dessert / ice cream"),
}

MEAL_KINDS = {"restaurant", "cafe", "fast_food"}

OVERPASS_MIRRORS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
]

# Photon (komoot's OpenStreetMap search): (search term, [osm_key:osm_value filters]) per kind.
PHOTON = {
    "park": [("park", ["leisure:park", "leisure:garden"])],
    "nature": [("nature", ["leisure:nature_reserve"])],
    "lake": [("lake", ["natural:water"])],
    "viewpoint": [("view", ["tourism:viewpoint"])],
    "museum": [("museum", ["tourism:museum"])],
    "gallery": [("gallery", ["tourism:gallery"]), ("art", ["tourism:gallery", "amenity:arts_centre"])],
    "arts_centre": [("centre", ["amenity:arts_centre"])],
    "theatre": [("theatre", ["amenity:theatre"])],
    "music_venue": [("music", ["amenity:music_venue", "amenity:arts_centre"])],
    "music_shop": [("music", ["shop:musical_instrument", "shop:music"])],
    "bookshop": [("book", ["shop:books"])],
    "library": [("library", ["amenity:library"])],
    "cinema": [("cinema", ["amenity:cinema"])],
    "historic": [("monument", ["historic:monument", "historic:memorial", "historic:fort", "historic:tomb"])],
    "mall": [("mall", ["shop:mall"])],
    "market": [("market", ["amenity:marketplace"])],
    "games": [("bowling", ["leisure:bowling_alley", "leisure:amusement_arcade"])],
    "worship": [("temple", ["amenity:place_of_worship"])],
    "pub": [("pub", ["amenity:pub", "amenity:bar"])],
    "cafe": [("cafe", ["amenity:cafe"]), ("coffee", ["amenity:cafe"])],
    "restaurant": [("restaurant", ["amenity:restaurant"])],
    "dessert": [("ice cream", ["amenity:ice_cream"])],
}


def _p(name, kind, lat, lon, **extra):
    return {"name": name, "kind": kind, "lat": lat, "lon": lon, **extra}


# Well-known places, always mixed into the live results (and the whole list when live data is down).
# Keys are regexes matched against the geocoded "city state" name. Coordinates are approximate.
CURATED = {
    "Bengaluru|Bangalore": [
        _p("Cubbon Park", "park", 12.9763, 77.5929),
        _p("Lalbagh Botanical Garden", "park", 12.9507, 77.5848, cost=30),
        _p("Sankey Tank", "lake", 13.0094, 77.5745),
        _p("National Gallery of Modern Art", "museum", 12.9886, 77.59, cost=20),
        _p("Blossom Book House, Church Street", "bookshop", 12.9753, 77.6047),
        _p("Bangalore International Centre", "arts_centre", 12.9719, 77.6412, cost=0),
        _p("The Humming Tree, Indiranagar", "music_venue", 12.9784, 77.6408, cost=600, alcohol=True),
        _p("Rangoli Metro Art Center (weekend performances)", "arts_centre", 12.9758, 77.6068, cost=0),
        _p("MTR, Lalbagh Road", "restaurant", 12.9552, 77.5855, cost=300, veg="veg_only", cuisine="south_indian"),
        _p("Vidyarthi Bhavan, Basavanagudi", "restaurant", 12.9452, 77.5713, cost=150, veg="veg_only", cuisine="south_indian"),
        _p("Brahmin's Coffee Bar", "cafe", 12.9465, 77.5687, cost=80, veg="veg_only", cuisine="south_indian"),
        _p("Matteo Coffea, Church Street", "cafe", 12.9752, 77.605, cost=350, veg="veg_options"),
        _p("Corner House, Residency Road", "dessert", 12.9688, 77.6032, cost=200, veg="veg_only"),
    ],
    "Delhi": [
        _p("Lodhi Garden", "park", 28.5933, 77.2197),
        _p("Sunder Nursery", "park", 28.5933, 77.244, cost=50),
        _p("Hauz Khas Lake & Deer Park", "lake", 28.5539, 77.1946),
        _p("Kiran Nadar Museum of Art, Saket", "museum", 28.5288, 77.2196, cost=0),
        _p("Triveni Kala Sangam", "arts_centre", 28.6247, 77.2336, cost=0),
        _p("India Habitat Centre", "arts_centre", 28.5893, 77.2252, cost=0),
        _p("Bahrisons Booksellers, Khan Market", "bookshop", 28.6002, 77.227),
        _p("Saravana Bhavan, Connaught Place", "restaurant", 28.6315, 77.2198, cost=350, veg="veg_only", cuisine="south_indian"),
        _p("Triveni Terrace Cafe", "cafe", 28.6247, 77.2338, cost=250, veg="veg_options"),
        _p("Cafe Lota, Crafts Museum", "cafe", 28.6136, 77.2425, cost=500, veg="veg_options"),
        _p("Andhra Bhawan Canteen", "restaurant", 28.6197, 77.2257, cost=250, veg="veg_options", crowd=True),
    ],
    "Gurugram|Gurgaon": [
        _p("Aravalli Biodiversity Park", "nature", 28.4867, 77.1058),
        _p("Leisure Valley Park", "park", 28.4648, 77.0711),
        _p("Museo Camera", "museum", 28.4416, 77.0947, cost=300),
        _p("Epicentre, Apparel House", "arts_centre", 28.4664, 77.0661, cost=300),
        _p("Galleria Market", "market", 28.4667, 77.0826, crowd=True),
        _p("Haldiram's, Sector 29", "restaurant", 28.4685, 77.0645, cost=350, veg="veg_only"),
        _p("Sagar Ratna, Sector 29", "restaurant", 28.4679, 77.0657, cost=350, veg="veg_only", cuisine="south_indian"),
        _p("Blue Tokai Coffee, Sector 15", "cafe", 28.4595, 77.0425, cost=350, veg="veg_options"),
    ],
    "Mumbai": [
        _p("Marine Drive promenade", "viewpoint", 18.944, 72.823),
        _p("Girgaon Chowpatty (bhel puri stalls)", "fast_food", 18.9545, 72.8135, cost=80, veg="veg_options", crowd=True),
        _p("Kala Ghoda art district", "historic", 18.9286, 72.8318, cost=0),
        _p("Hanging Gardens, Malabar Hill", "park", 18.9566, 72.8053),
        _p("CSMVS Museum", "museum", 18.9269, 72.8327, cost=150),
        _p("Jehangir Art Gallery", "gallery", 18.9275, 72.8316),
        _p("Kitab Khana, Fort", "bookshop", 18.9324, 72.834),
        _p("NCPA, Nariman Point", "theatre", 18.9253, 72.8203, cost=600),
        _p("Swati Snacks, Tardeo", "restaurant", 18.9724, 72.8146, cost=450, veg="veg_only"),
        _p("Kyani & Co.", "cafe", 18.9449, 72.8295, cost=250, veg="veg_options"),
    ],
}
