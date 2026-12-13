"""What the vision model says in the demo's week (sim.py): pets and false alarms (RECORDED: real answers of the
model on the demo house's cameras, used first; PET, EMPTY, GARDEN_NIGHT: the others), the garden watch, the
break-in, the empty rooms during the alarm, the incident summaries."""

# person check (a camera's detection) -> description
PET = {
    "living_room": ["A black cat walks across the living room rug towards the sofa, then sits by the coffee table.",
              "A cat is curled up on the grey sofa; it lifts its head and looks towards the camera."],
    "kitchen": ["A cat jumps down from a kitchen chair and walks towards its bowls near the fridge.",
                "A cat sits on the kitchen floor next to the table, grooming itself."],
}
EMPTY = {
    "living_room": ["The living room is empty: sofa, coffee table and rug, nothing moves between the frames.",
              "No one in the living room; the light changes slightly on the floor near the window."],
    "kitchen": ["An empty kitchen with the table and chairs in place; nothing moves between the frames.",
                "The kitchen is empty; only the light from the window changes between the frames."],
    "garden": ["An empty garden: the lawn, the tree and the fence, leaves moving in the wind.",
               "Nobody in the garden; a branch moves in the wind in front of the camera."],
}
GARDEN_NIGHT = ["The garden at night in infrared: the lawn and the tree are still, no person or animal is visible.",
                "An empty garden at night; a moth flies close to the camera lens, causing a bright blur.",
                "Night view of the garden: rain drops on the lens, no one is there.",
                "The garden at night: a branch of the tree moves in the wind in the infrared light; no one is there."]

# the garden watch (a passer-by who walked into the garden, then left)
GARDEN_PERSON = ("A person in a dark jacket stands near the fence at the back of the garden, looking towards the "
                 "house, then walks along the lawn.")
GARDEN_CHECK_SEEN = "A person in a dark jacket is still in the garden, near the tree, looking at the windows."
GARDEN_CHECK_GONE = "The garden is empty now; the floodlight lights the lawn and no one is visible."
GARDEN_CHANGES_GONE = "The person who was near the tree is no longer there."

# the break-in: (room, phase) -> (description, changes, burglary)
INTRUDER = {
    ("kitchen", 0): ("A person in a black hoodie and gloves climbs in through the open kitchen window and looks "
                     "around the room.", "The kitchen window is now open and a person has entered.", True),
    ("kitchen", 1): ("A hooded person stands by the kitchen table, opening a drawer, then turns towards the "
                     "living room as the siren sounds.", "A drawer has been opened; the person moved to the table.",
                     True),
    ("living_room", 0): ("A person in a black hoodie walks fast through the living room towards the front door, carrying "
                   "a small bag.", "A person has appeared in the living room.", True),
    ("living_room", 1): ("The hooded person turns back from the front door, drops the bag and reaches up towards the "
                   "camera.", "The person came back towards the camera; a bag lies on the floor near the sofa.", True),
    ("garden", 0): ("A person in a black hoodie runs across the garden towards the back fence and climbs over it.",
                    "A person is now running across the lawn.", True),
}
AFTER = {
    "living_room": ("The living room is empty; a small bag lies on the floor near the sofa, the lights are off.",
              "The person has left the living room."),
    "kitchen": ("The kitchen is empty; the window is wide open and a drawer is pulled out.",
                "The person has left the kitchen; the window stays open."),
    "garden": ("The garden is empty, lit by the floodlight; nobody near the fence.", "The person has left the garden."),
}
QUIET = {
    "living_room": "The living room is empty and dark; nothing has changed since the previous image.",
    "kitchen": "The kitchen is empty, the window still open; nothing has changed since the previous image.",
    "garden": "The garden is empty in the floodlight; nothing has changed since the previous image.",
}

# the incident's summaries, in order (then the last one again): (text, burglary likelihood, humans seen)
SUMMARIES = [
    ("Someone climbed in through the kitchen window and is searching the kitchen: a drawer is open. The sirens are "
     "sounding. This looks like a burglary in progress.", 0.95, True),
    ("The intruder crossed the living room towards the front door with a bag, then turned back as the sirens "
     "kept sounding, dropped the bag near the sofa and reached for the living room camera, which has shown "
     "nothing since.", 0.9, True),
    ("The intruder ran out through the garden and climbed over the back fence. No one has been seen in the house "
     "since. The kitchen window is still open and the living room camera gives no picture.", 0.6, True),
    ("The kitchen and the garden have been empty for several minutes. The kitchen window is open and a drawer is "
     "pulled out; the living room camera is still dark. Nothing else moves.", 0.3, False),
]
# then, while the alarm goes on with nobody there, in turn
LATER = [
    ("Still no one in the kitchen or the garden. The open kitchen window and the dark living room camera are the "
     "only signs left of the break-in.", 0.2, False),
    ("Nothing has moved since the last summary: the kitchen and the garden are empty, the kitchen window is still "
     "open.", 0.15, False),
    ("The kitchen and the garden stay empty and calm. No one has come back since the intruder fled through the "
     "garden.", 0.15, False),
]

# the vision model's real answers on the demo house's cameras for pets and false alarms, by (camera, status): used first
RECORDED = {
    ('kitchen', 'false_positive'): [
        "No human or pet is detected in any of the frames. The kitchen and dining area remain unchanged across the sequence.",
    ],
    ('kitchen', 'pet'): [
        "A cat is visible in the room, with no person in the frames.",
        "A dark-colored cat is standing and walking on top of a dining table in the kitchen area across all three frames.",
        "No human is visible across all frames. A cat is present walking near the dining table and the refrigerator in the kitchen area.",
        "No human is visible across all frames. Two cats are present: one cat is sitting atop the cat tree in the background near the window throughout all frames, and another cat is walking on the floor near the dining table and kitchen area, shifting its position slightly from frame to frame.",
        "No human is visible across the frames. A cat is present, walking across the dining table from left to right.",
        "No human is visible across the frames. A small cat (pet) is visible in the kitchen area near the refrigerator in the second and third frames, moving slightly towards the center of the room.",
        "No human is visible in any of the frames. A cat is present in the kitchen area between the refrigerator and the dining table, standing and walking slightly toward the window across the sequence.",
        "No human is visible in any of the frames. A cat is visible walking from the center of the kitchen floor near the refrigerator towards the background near the dining table and cat tree across the frames.",
        "No humans are visible in any of the frames. Two cats are present: one dark cat is near the patio door by the plants on the left, and a ginger cat is moving from the center foreground toward the refrigerator between frames.",
    ],
    ('garden', 'false_positive'): [
        "No human or cat is visible in any of the frames. The camera shows a backyard with fallen leaves, a deck chair, and a cat tree visible through a window.",
        "No humans or cats are visible in any of the frames. The backyard shows a lawn covered in fallen leaves, a tree with a hanging pink lantern, and raised garden beds.",
        "The sequence of frames shows an empty backyard at night with no humans or cats present. The lighting and environment remain consistent across all images.",
    ],
    ('living_room', 'pet'): [
        "A cat is visible in the room, with no person in the frames.",
        "A cat is visible on top of the small wooden coffee table in front of the grey sofa. Across the frames, the cat stands up and moves slightly on the table.",
        "No human is visible across the three frames. A dark cat appears on the colorful rug near the coffee table in the third frame.",
        "No human is visible in any of the frames. A black cat is visible in the living room in images 1, 2, and 3, moving from the bottom left foreground near the TV stand across the floor towards the colorful rug before leaving the frame.",
        "No humans are detected in any of the frames. A cat is visible, initially standing on the rug near the coffee table in the first frame, and it remains in the living room area across the sequence.",
    ],
}
