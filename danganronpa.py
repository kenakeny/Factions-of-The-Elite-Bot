import discord
from discord.ext import commands
from discord import app_commands
import asyncio

# ---------------- CONFIG ----------------

PARTICIPANT_ROLE_ID = 1462060783180714179
INVESTIGATION_CHANNEL_ID = 1462084263469121680
CLASS_TRIAL_CHANNEL_ID = 1462084438346305710 
MIN_VOTES = 8
VOTE_DURATION = 300  

RED = discord.Color.dark_red()

# ---------------- COG ----------------

class Danganronpa(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.investigation_unlocked = False

    # ===================== PRE-MURDER =====================

    @app_commands.command(
        name="premurder",
        description="Begin the killing game"
    )
    async def premurder(self, interaction: discord.Interaction):

        # -------- ADMIN CHECK --------
        if not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message(
                embed=discord.Embed(
                    description="You must be an **Administrator** to use this command.",
                    color=RED
                ),
                ephemeral=True
            )
            return

        # -------- CHANNEL CHECK --------
        if interaction.channel_id != INVESTIGATION_CHANNEL_ID:
            await interaction.response.send_message(
                embed=discord.Embed(
                    description="This command can only be used in the **investigation channel**.",
                    color=RED
                ),
                ephemeral=True
            )
            return

        channel = interaction.channel

        # -------- STORY PARTS (DO NOT MODIFY TEXT) --------
        parts = [

            # ---------- PART 1 ----------
            """Those who have committed grave sins during their lifetime must undergo a final trial before receiving their place in the world beyond. 16 sinners find themselves entrapped in a hall with glass stairways leading up to a seemingly endless abyss. An abyss that will only open for those who achieve salvation, and glass that cracks by the step of a sinner.

 A pit of fire, right at the centre of the room, with floating words above. "Those who wish for salvation and climb the glass stairway must do what they do best, taking the life of another, and coming out undiscovered. This is your final sin. This is Purgatory." 

The sinners find themselves trapped in a pentagonal room with two doors on each side. Unfamiliar faces all around, yet something eerily similar in all of them. One attempts to step on the glass staircase and watches it shatter. 


“Where are we?” asked someone.

“This place is strange…”

“I was just driving. Where the fuck am I?”

Just a veil of confusion and uncertainty. The hall was massive, pentagonal and inexplicable. There was a pit in the center, massive and hot. A burning flame was raging from the pit threatening to engulf all of them.

“That goes very deep. I wouldn’t wanna fall in that.”

“Seriously, where am I? Who are you people? Why did you bring me here?”

“See, that’s funny. I wanna ask the same thing.”

Someone claps their hands. “Now, now. It’s clear we’re all in the same boat. My name is James Moriarty. How about we first learn each other’s names, hm?”

They hesitate but with no other option introductions take place. Hannibal Lecter, Dexter Morgan, Joe Goldberg, Zodiac Killer, John Kramer, Jack the Ripper, Jason Voorhees, Vaas Montenegro, Michael Myers, Annie Wilkes, Judge Holden, Anton Chigurh, James Moriarty, The Joker, Norman Bates and John Doe.

The introductions end in an awkward quiet manner, sixteen names hanging in the air like unfinished sentences. """,

            # ---------- PART 2 ----------
            """Before anyone can speak further, the fire at the center of the pit surges upward and the floating text rearranges itself, slower now, deliberately.

“This is Purgatory. You are dead. All who stand here have taken life, not by accident, not once. To leave this place and ascend the glass stairway, you must take the life of another and remain undiscovered. Fail, and you will remain here for eternity.”

“That’s it?” Joe says. “That’s your explanation?”

“You expect us to believe a flaming hole is running a murder game?” Vaas scoffs.

“This isn’t a game,” John Kramer says, eyes fixed on the fire. “It’s a test.”

Norman shakes his head, backing away. “No. No, I didn’t die. I would remember that.”

The text answers immediately.

“You will remember nothing that matters. This is the only way your soul proceeds.”

Jason steps toward the glass stairway again, pressing his boot down harder this time. The glass fractures instantly, spiderwebbing beneath him. He steps back without comment.

“So even brute force doesn’t work,” Moriarty mutters. “Lovely.”

No one argues after that. When the platform rises from the pit and the message explains that resting quarters are available below, they choose not to descend yet. Someone suggests exploring together. No one disagrees.

They move as a group, wary but curious. The Lounge unsettles them with how welcoming it feels, the fire there refusing to die even when water is thrown on it. The Gallery hits harder. Sixteen images, each unmistakably personal. Some stare too long. Some turn away immediately. No one admits which is theirs. They notice an empty painting right in the middle.

The Nursery makes Norman visibly uncomfortable. The cradle is too large. It’s clean and tidy, giving off a homely feeling. 

The Church is quiet, heavy, the headless statue kneeling as if in shame. There is a book right under the statue, but its pages are empty. The Baptism Hall glows softly, water and floors impossibly clean. There are tables arranged, as well as a supply of holy water. A floating text says, “You can get cleansed on Sundays only.”
 
The Brothel earns snorts and nervous laughter, but no one stays long. Some were shocked by the plethora of items available in this room, along with the neatness of it. Mostly sex toys like phallics, fleshlights or cuffs and chokers. There were also some pills and exotic chocolate. 

The Library forces silence the moment they step inside, walls replaced by the leather hardcover of book shelves and the smell of old rusty paper. The books are kept uniformly and orderly. When they finally reach the Treasury, conversation stops entirely.

Weapons. Chains. Tools meant for hands that already know what to do.

No one moves at first.

Then Judge Holden steps forward.

“If this place rewards resolve,” he says calmly, reaching for a hammer, “then hesitation is death.”

Joe grabs his arm. “You don’t get to decide that.”

Holden wrenches free and swings. The hammer does not hit Joe, but the stone beside him explodes with force. Jason steps in immediately. Michael follows. Anton does not move, but his attention sharpens.

“Back off,” Vaas says, half-grinning, half-tense.

Jack the Ripper laughs softly. Zodiac scratches a mark into the wall.

The scuffle is brief and ugly. Someone goes down hard. Someone else bleeds. Holden does not hesitate, and that is enough. When it ends, he is standing, weapon in hand, breathing steady.

“It is now 10 pm. All players are requested to stop all contact and move to their sleeping quarter.”

An announcement said such.

The stairway in the center extends below, taking them down deeper into the pit. Stone beds, no walls, the heat merciless and inescapable. No one sleeps well. One might say sleeping so close to hellfire is a punishment of being a sinner. Or their motive to kill and escape this place.
""",

            # ---------- PART 3 ----------
            """At exactly 8 am in the morning, the system announces the day. The platform rises again, and when they return to the upper level, the change is immediate.

The Baptism Hall is no longer open.

Jason and Michael stand at its entrance. Joker leans against the wall nearby. Chains hang at their sides. The water is untouched and unreachable, behind them.

“What the hell is this?” Dexter asks.

Holden steps forward, now armed properly, more than one weapon visible. “Order.”

Joe scoffs. “You think you run this place now? Could’ve been less conspicuous.”

Holden replies, “If we’re all killers, stealth doesn’t matter. This place doesn’t reward caution. Violence rules. We will control the weapons. We will decide who dies. That is the only way this ends quickly.”

“And if we don’t agree?” Moriarty asks.

“Then don’t join,” Holden says. “If you want protection, access to holy water, or a future, meet me in the Library.”

They test the Treasury next. Empty. The Brothel too. Stripped clean. He really had taken control of all possible physical weapons.

“That was fast,” Vaas mutters.

People drift away in twos and threes after that, voices low.
 
Dexter, Joe, Moriarty, and Hannibal linger near the Gallery, talking quietly, watching the guards.
 
Kramer and Zodiac spend time near the sealed door, scribbling notes, arguing without sound. 

Jack, Anton, and Vaas exchange looks that need no explanation. They eyed Holden’s group with fury.

Later, in the Library, Holden sits at the center of the carpet, calm, waiting.

John Doe sits beside him, already writing.

Annie arrives last. She pauses at the entrance, sees them together, and smiles softly before stepping inside.

Something irreversible has begun.
""",

            # ---------- PART 4 ----------
            """The next stretch of time feels unstable, like the place itself is watching to see who blinks first.

Zodiac and John Kramer spend most of it near the sealed door. The mark on it does not change, no matter how many symbols Zodiac compares it to, no matter how long Kramer stares at it in silence with his hands clasped behind his back. They try pressure, alignment, timing, even blood. Nothing happens.

“This door isn’t locked,” Kramer says finally. “It’s waiting.”

“For what?” Zodiac asks.

Kramer shakes his head. “For someone to understand what it is.”

They leave it unresolved, but not forgotten.

Later that day, they notice Judge Holden walking past. Joker trails behind, swinging a chain lazily. Both of them are armed, walking without urgency, without hiding it. They head toward the Brothel.

Zodiac slows his steps. Kramer does the same.

“Don’t,” Kramer murmurs. “Just watch.”

The door closes behind them.

The sound comes a few seconds later.

Not laughter. Not words. Screaming. Muffled, raw, cut short, then dragged back out again. Zodiac clenches his fists. Kramer does not move.

“That’s not punishment,” Zodiac says quietly. “That’s indulgence.”

The door eventually opens. Holden walks out first, calm, adjusting his sleeves. Joker follows, grinning faintly. They say nothing. None of them look back.
When the day ends, an announcement comes. Just a recorded voice used at specific time intervals. It doesn't provide them any explanation of what this place is. No matter how they try to ask. Nothing more than what they already know. 

That night, Dexter sits low in the sleeping ring with his arms crossed. Joe paces. Hannibal watches in silence. Moriarty speaks last.

“John Doe,” he says. “Did anyone else see him earlier?”

“He was bleeding,” Joe replies. “Walking toward the Brothel.”

“And he never came back,” Dexter adds.

Hannibal hums softly. “Interesting choice. Cruelty without necessity.”

Moriarty nods. “Which means something worse is coming. Holden isn’t hiding anymore. We need leverage.”

“Against armed men?” Joe asks.

“Against their ideology,” Moriarty replies. “We talk to the ones standing guard. See if there’s still a person with reason.” 

They try the next morning.

Jason does not answer questions. Michael does not react at all. Joker just laughs.

“You boys look tense,” he says. “Try not to blink.”

The weapons answer for them.

Elsewhere, Jack steals the coins across the floor of the Treasury. Anton watches the hall. Vaas grins, holding a crude mold they found discarded nearby. Their goal was to melt these coins into the mold and form their own weapons. They wished to eliminate Holden’s group with brute force. Fight fire with fire, so to speak.

“Metal’s metal,” Vaas says. “Fire’s fire.”

They move to the Lounge. The fire there burns brighter than it should. When Vaas lowers the mold toward it, his grin vanishes. His eyes widened. He drops everything.

Coins scatter across the floor as he collapses.

“Vaas?” Jack snaps.

No response.

They drag him back before anyone else arrives.""",

            # ---------- PART 5 ----------
            """By evening, John Doe appears.

He stumbles into the open, barely upright. His clothes are torn. His skin is bruised and cut deep enough to matter. His hands shake. He does not speak. No one blocks his path. Even Jason looks away.

“They didn’t kill him,” Joe whispers later. “Why?”

Hannibal answers quietly. “Because survival was never the point.”

By then, Moriarty has already spoken to Jack and Anton. The conclusion comes quickly. If they need someone close to Holden, there are only two possibilities.
Joker or Annie Wilkes. Joker is his right hand man who takes part in any and all of his abuse, violence and exploitation. Annie is his voice of reason. She’s been seen going to the Nursery with him multiple times.

A note appears in the Library that night, slid carefully beneath a book.

Meet us in the Gallery. 9 pm. We need to talk.

Annie reads it. Hesitates. Writes back.

“I joined him to stop him. I don’t think I can anymore. Something terrible is about to happen.”

She passes the note to Moriarty as she walks toward the Nursery, eyes down, hands steady.

At 9, the Gallery fills quietly. Moriarty and Hannibal enter. They were the ones who arranged this meeting. Annie was already present. She looked tired. Some time after, Jack, Anton and Vaas also appeared.

“I contacted them too,” said Moriarty.

He explained he wanted to get as many heads as possible to both isolate Holden from his crew as well as deal with him. Annie nodded in understanding. 

“He’s not afraid of being caught,” she says. “He thinks that’s part of it now. He’s enjoying this.”

“What about John Doe?” Hannibal asks.

Annie swallows. “He won’t survive another night like that.”

Anton clenches his jaw. “So what’s the plan?”

Annie exhales. “I’ll tell you everything I know. We need to get John Doe out. Before Holden decides to make an example.”

A distant sound cuts her off.""",

            # ---------- PART 6 ----------
            """Bells. They ring once. Then again. The Gallery wall shifts. Empty at first. Then it fills. They peered into what appeared to be a faint image forming before the Canvas. The Judge, in all his glory, was perched upon a cross, his hands and legs nailed into the cross at the sight of what looked like a ghastly recreation of the great crucifixion. It was in the Church. Before the headless figure itself. Dexter and Joe arrive in the Gallery mid-chaos, voices raised. “What the hell is happening?”

No one answers. They run out. Everyone was present near the central pit, startled as they returned to the confines of reality upon the resounding toll of a bell ringing from across the hallway. They first rushed towards the Church, mortified at the sight of the supposed Devil nailed down below the Headless God as if he was a sacrifice. Trying to further unwrap the chaos, they decide to follow the sound of the bell. The group followed expectantly to find that it was coming from behind the room with no entrance, marked ???. 

“Did anyone do this?” Joe inquired.

“That door? We never got it to open,” muttered Zodiac.

“Then why now?” Kramer asks.

Moriarty said, “This must be a sign that something changed…”

Hesitantly, they stared at the crimson gates until Annie walked past and gently pushed the door. It swung open with immense force, revealing what appeared to be a courtroom. Dust-choked light filters through towering windows onto a silent courtroom. The bench atop looms empty, draped in tattered velvet. Chains hang where gavels should rest. Whispered verdicts cling to the air, and every creaking step feels pre-decided, as if justice itself is watching and unseen. Floating text appears again. “Hearken, thee sinners, for thou standest accused. Among thy number hath wrought their final sin; banish thou the killer unto the depths of Purgatory as thy last penance, seek out the hand that dealt death, deliver them unto justice, and by this final act of virtue, may thy souls yet grasp salvation.”
"""
        ]

        # -------- ACK COMMAND --------
        await interaction.response.send_message(
            embed=discord.Embed(
                description="🩸 **The killing game has begun.**",
                color=RED
            ),
            ephemeral=True
        )

        # -------- SEND EMBEDS WITH INTERVALS --------
        for idx, text in enumerate(parts):
            embed = discord.Embed(
                description=text,
                color=RED
            )
            await channel.send(embed=embed)

            if idx < len(parts) - 1:
                await asyncio.sleep(240)

    # ===================== POST-MURDER =====================

    @app_commands.command(
        name="postmurder",
        description="Begin the investigation phase"
    )
    async def postmurder(self, interaction: discord.Interaction):

        # -------- ADMIN CHECK --------
        if not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message(
                embed=discord.Embed(
                    description="You must be an **Administrator** to use this command.",
                    color=RED
                ),
                ephemeral=True
            )
            return

        # -------- CHANNEL CHECK --------
        if interaction.channel_id != INVESTIGATION_CHANNEL_ID:
            await interaction.response.send_message(
                embed=discord.Embed(
                    description="This command can only be used in the **investigation channel**.",
                    color=RED
                ),
                ephemeral=True
            )
            return

        self.investigation_unlocked = True

        await interaction.response.send_message(
            embed=discord.Embed(
                description="🔍 **The investigation phase has begun.**\nParticipants may now use `/investigate`.",
                color=RED
            )
        )

    # ===================== INVESTIGATE =====================

    @app_commands.command(
        name="investigate",
        description="Investigate a location"
    )
    @app_commands.describe(room="Choose a room to investigate")
    @app_commands.choices(room=[
        app_commands.Choice(name="Church", value="Church"),
        app_commands.Choice(name="Gallery", value="Gallery"),
        app_commands.Choice(name="Library", value="Library"),
        app_commands.Choice(name="Brothel", value="Brothel"),
        app_commands.Choice(name="Treasury", value="Treasury"),
        app_commands.Choice(name="Baptism Hall", value="Baptism Hall"),
        app_commands.Choice(name="Lounge", value="Lounge"),
        app_commands.Choice(name="Grail Room", value="Grail Room"),
        app_commands.Choice(name="???", value="???"),
        app_commands.Choice(name="Nursery", value="Nursery"),
    ])
    async def investigate(
        self,
        interaction: discord.Interaction,
        room: app_commands.Choice[str]
    ):

        # -------- CHANNEL CHECK --------
        if interaction.channel_id != INVESTIGATION_CHANNEL_ID:
            await interaction.response.send_message(
                embed=discord.Embed(
                    description="This command can only be used in the **investigation channel**.",
                    color=RED
                ),
                ephemeral=True
            )
            return

        # -------- PHASE CHECK --------
        if not self.investigation_unlocked:
            await interaction.response.send_message(
                embed=discord.Embed(
                    description="The investigation has not begun yet.",
                    color=RED
                ),
                ephemeral=True
            )
            return

        # -------- ROLE CHECK --------
        participant_role = interaction.guild.get_role(PARTICIPANT_ROLE_ID)
        if participant_role not in interaction.user.roles:
            await interaction.response.send_message(
                embed=discord.Embed(
                    description="Only **participants** may investigate.",
                    color=RED
                ),
                ephemeral=True
            )
            return

        ROOMS = {

            "Church": {
                "flavor": "You see Judge Holden’s body laying below the altar, a bizarre and unruly sight. What will you find at the site of the death?",
                "clues": {
                    "Body": "His body was stationed right below the statue of the Headless Godly Figure. A large pool of blood was found beneath Holden’s body, indicating prolonged bleeding.",
                    "Hand": "His left hand was pinned to the altar by a single iron nail, driven completely through the palm.",
                    "Altar": "Coins and broken chains were deliberately arranged around the body, soaked in blood.",
                    "Face": "His facial expression showed a clear smile.",
                    "Hammer": "A hammer was discovered on the floor directly beneath his right hand, within immediate reach.",
                    "Book": "The previously empty book on the altar now contains two verses:\n“The thief comes only to steal and kill and destroy; I have come that they may have life, and have it to the full.”\n“For it is with your heart that you believe and are justified, and it is with your mouth that you profess your faith and are saved.”",
                    "Talk to Jason": "“Why are we being tested like this, why must things go this way. My undying loyalty to the Judge is enough proof that I would never do this, besides I was in the Baptism Hall the entire time.”"
                }
            },

            "Gallery": {
                "flavor": "The place where most people were gathered during the time of his death. An exorbitant showcase of the sinners, awaiting their final sin.",
                "clues": {
                    "17th Painting": "The empty painting now has been replaced with a picture of Holden’s corpse as he was staked down and crucified. It was a spitting image of the exact murder scene. The only difference was the presence of foam drooling out of his mouth, which was not seen on the actual body.",
                    "Surroundings": "The room feels stuffy from all the people that were gathered here. I’ll eventually have to check all their alibis.",
                    "Talk to Hannibal": "“My methods are not so cruel and brutal, I would rather they die quick, regardless of their wrongdoings. Although our plans fell through, this can be counted as a victory, can’t it?”",
                    "Talk to Moriarty": "“A lot of people were gathered in the gallery when that painting painted itself onto the blank canvas in the center. It was me, Hannibal, Annie, Anton, Jack and Vaas.”",
                    "Talk to Jack": "“We were contacted by Hannibal and Moriarty. They wanted us to distract the guards near the Baptism Hall while one of theirs was supposed to poison Judge Holden. But seeing the body, it’s clear he died of prolonged bleeding.”",
                    "Talk to Anton": "“Before coming here with Vaas and Jack, I saw Michael standing guard at the door of the Baptism Hall.”"
                }
            },

            "Library": {
                "flavor": "The silent whispers of those who seek to learn about Purgatory, come forth and claim your rightful knowledge.",
                "clues": {
                    "Floor": "The book called “Foxe’s Book of Martyrs” was found on the floor.",
                    "Talk to Kramer": "He pointed at the shelves to the Old Testament. It had been taken off the shelf ever so slightly. I take it out and read what it says on the cover page. “Those who seek salvation must obey God.” The book looked ancient and overused, pages turned countless times shown in its creases and tears.",
                    "Old Testament": "A piece of paper is found tucked at the cover, which says; “9. Hellfire that causes hallucinations…”",
                    "Talk to Zodiac": "He wrote on a piece of paper. “A few hours ago I saw Holden reading that book on the floor.” He pointed at some books on the shelves too. Scavenging through, it is noticeable that the same volume of different books have been pulled out slightly as well. It is specifically volume 10.",
                    "Pull the suspicious books": "The bookshelves start rotating to reveal a secret path. It shocked you, Kramer and Zodiac. You all followed this passageway, leading to the Baptism Hall. The opening in the Baptism Hall was the cupboard where stone utensils were kept to store holy water. Once the cupboard opened the entrance and you entered, it relocated to close the entrance."
                }
            },

            "Brothel": {
                "flavor": "The epiphany of lust and sin.",
                "clues": {
                    "Items": "Some of the things in the brothel seem to be missing. These notably include objects like chokers and chains, as well as pills that were present before are nowhere to be seen.",
                    "Bed": "There are blood marks on the bed and floor from the torture that [insert roller] had undergone.",
                    "Phallic": "The phallic glistens as if it had been in contact with oil or lubrication. Was someone abused here? Must’ve been [insert roller]. He looked traumatised.",
                    "Talk to Joker": "“Fingernails are interesting you see! You can slip them out and grow right back. It's a shame it takes so long, I wish I could speed up the process. I may enjoy such endeavours, but I would never relish the day of the death of my victim for it would bring me no joy to torment someone who cannot feel it. Holden had it coming, sooner or later.”"
                }
            },

            "Treasury": {
                "flavor": "What good is a treasury without its treasures?",
                "clues": {
                    "Room": "Upon entering one will notice that the room has been tampered with.",
                    "Chest": "The chest in the corner hoarding the weapons was laying wide open and emptied.",
                    "Floor": "A lot of the coins are missing and so are the chains.",
                    "Talk to Anton": "“We tried to make a weapon of our own by using the fire by the Lounge to melt the coins into a mold. However, something happened to Vaas and we failed.”"
                }
            },

            "Baptism Hall": {
                "flavor": "The hideout of those who followed Holden. What will you find here? Will you be cleansed or be corrupted even further? Maybe come back on a Sunday.",
                "clues": {
                    "Vial": "Remains of a broken vial found on the floor near the tub. Its contents were empty and it had a pungent odour.",
                    "Tables": "The tables were now jam packed with all the weapons Holden had been hoarding and safe-guarding with his goons. There are knives, hammers, maces, chokers, chains and such.",
                    "Platform": "The platform for baptism is wet. Did someone get baptised?",
                    "Talk to Michael": "“I was standing outside the Baptism Hall watching guard, some time before 9 pm. I did not see anyone leave the Church.”",
                    "Talk to Zodiac after entering from the Library": "“This is strange, are all the rooms connected like this? How did I know about this? Astute Observation is all. Why did the Library lead here?”",
                    "Cupboard": "I tried to interact with the cupboard to find a way back to the Library. I found nothing. Michael and Kramer moved the water tap upwards and the tub revealed a staircase underneath it. It led to another staircase leading up to the Nursery. All of us head there."
                }
            },

            "Lounge": {
                "flavor": "Must you find comfort and solace in God’s warmth, or be burned by it, is all brought upon by your sins.",
                "clues": {
                    "Fireplace": "To everybody’s shock, the eternal hellfire had been extinguished. Upon further examination, there are no signs of a fire.",
                    "Talk to Vaas": "“I recall myself having an encounter with somebody while I was drifting to sleep. It was strange, we exchanged efforts for a while until he got behind me and disappeared. Damn him. As for what I was doing here, it is no use anymore.”",
                    "Coins": "Coins are found scattered around the floor.",
                    "Talk to Joe": "“This room feels really comfortable, for the first time in a while I felt Love. But then Holden showed up and sat across me, he looked mortified. I could not feel Love anymore.”"
                }
            },

            "Grail Room": {
                "flavor": "Do sinners wish for hope or despair?",
                "clues": {
                    "Chalice": "The singular grail contained in this room was now broken and unusable.",
                    "Room": "There are traces of blood splattered on the floor, the room has a pungent smell.",
                    "Talk to John Doe": "“Scratches. Scratches! All I could feel was them scratching over my skin until I drenched in my own blood. I hated it, I wanted to die and I did not hope for any sort of Salvation. Alas! I fainted the moment my blood was extracted.”"
                }
            },

            "???": {
                "flavor": "Face your sins and face your justice.",
                "clues": {
                    "Room": "Reveals a court room that has a good amount of tables and chairs on either side of a pathway through the middle of the room.",
                    "Bench": "The pathway leads to the bench of the judge in a normal courtroom.",
                    "Pedestal": "Engraving of “¿¿¿”.",
                    "Round Table": "There’s a massive round table with podiums all around it with the sinner’s names on them. Holden’s podium is marked with a cross.",
                    "Talk to Dexter": "“This room is weird. This whole time the locked room was a court? Pretty nostalgic.” He smells odd."
                }
            },

            "Nursery": {
                "flavor": "Is there any innocence in sinners?",
                "clues": {
                    "Cradle": "Upon close inspection the cradle looks slightly messy.",
                    "Books": "There is a copy of the Old Testament kept along with a bunch of children’s picture books.",
                    "Chocolate": "Wrappers of chocolate can be found below the cradle.",
                    "Talk to Annie": "“Oh Holden, were my words not enough to protect you. I have spent most of my time here and now with nobody to talk to.”",
                    "Talk to Zodiac after entering from the Baptism Hall": "“Another connection. Once is a coincidence. Twice is a pattern.”",
                    "Stairs": "The cradle moved back into place once everyone entered, leaving no way to go back to the Baptism Hall. Before you could search for another passageway, the announcement rang that it was now time for the class trial."
                }
            }
        }

        data = ROOMS[room.value]

        class ClueSelect(discord.ui.Select):
            def __init__(self):
                options = [
                    discord.SelectOption(label=key)
                    for key in data["clues"].keys()
                ]
                super().__init__(
                    placeholder="Select a clue",
                    options=options
                )

            async def callback(self, select_interaction: discord.Interaction):
                clue = self.values[0]
                await select_interaction.response.send_message(
                    embed=discord.Embed(
                        title=clue,
                        description=data["clues"][clue],
                        color=RED
                    ),
                    ephemeral=True
                )

        view = discord.ui.View()
        view.add_item(ClueSelect())

        await interaction.response.send_message(
            embed=discord.Embed(
                title=room.value,
                description=data["flavor"],
                color=RED
            ),
            view=view
        )


    # ===================== VOTING =====================

    @app_commands.command(
        name="voting",
        description="Begin class trial voting"
    )
    async def voting(self, interaction: discord.Interaction):

        # -------- ADMIN CHECK --------
        if not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message(
                "Only administrators can start voting.",
                ephemeral=True
            )
            return

        # -------- CHANNEL CHECK --------
        if interaction.channel_id != CLASS_TRIAL_CHANNEL_ID:
            await interaction.response.send_message(
                "Voting can only be used in the **class trial channel**.",
                ephemeral=True
            )
            return

        guild = interaction.guild
        participant_role = guild.get_role(PARTICIPANT_ROLE_ID)

        if not participant_role:
            await interaction.response.send_message(
                "Participant role not found.",
                ephemeral=True
            )
            return

        # ===================== ACCOMPLICE VOTE =====================

        accomplice_votes = {"Yes": [], "No": []}
        voters = set()

        class AccompliceView(discord.ui.View):
            def __init__(self):
                super().__init__(timeout=VOTE_DURATION)

            async def interaction_check(self, i: discord.Interaction) -> bool:
                if participant_role not in i.user.roles:
                    await i.response.send_message(
                        "Only participants may vote.",
                        ephemeral=True
                    )
                    return False
                if i.user.id in voters:
                    await i.response.send_message(
                        "You already voted. Votes cannot be changed.",
                        ephemeral=True
                    )
                    return False
                return True

            @discord.ui.button(label="Yes", style=discord.ButtonStyle.green)
            async def yes(self, i: discord.Interaction, _):
                voters.add(i.user.id)
                accomplice_votes["Yes"].append(i.user)
                await i.response.send_message(
                    "✅ Your vote **YES** has been recorded.",
                    ephemeral=True
                )

            @discord.ui.button(label="No", style=discord.ButtonStyle.red)
            async def no(self, i: discord.Interaction, _):
                voters.add(i.user.id)
                accomplice_votes["No"].append(i.user)
                await i.response.send_message(
                    "❌ Your vote **NO** has been recorded.",
                    ephemeral=True
                )

        embed = discord.Embed(
            title="🗳️ Class Trial Vote",
            description=(
                "**Do you think there was an accomplice (Club’s Buff)?**\n\n"
                f"Voting ends in **5 minutes**.\n"
                f"Votes required to pass: **{MIN_VOTES}**"
            ),
            color=discord.Color.dark_red()
        )

        await interaction.response.send_message(embed=embed, view=AccompliceView())
        await asyncio.sleep(VOTE_DURATION)

        # -------- ACCOMPLICE RESULTS --------

        result_lines = []
        winning_option = None

        for option, users in accomplice_votes.items():
            if users:
                names = ", ".join(u.display_name for u in users)
                result_lines.append(f"**{option} ({len(users)}):** {names}")
                if len(users) >= MIN_VOTES:
                    winning_option = option
            else:
                result_lines.append(f"**{option} (0):** No votes")

        result_embed = discord.Embed(
            title="🗳️ Accomplice Vote Results",
            description="\n".join(result_lines),
            color=discord.Color.dark_red()
        )

        if not winning_option:
            result_embed.add_field(
                name="Result",
                value="❌ **Majority not reached**",
                inline=False
            )
            await interaction.followup.send(embed=result_embed)
            return
        else:
            result_embed.add_field(
                name="Result",
                value=f"✅ **Majority reached — {winning_option}**",
                inline=False
            )

        await interaction.followup.send(embed=result_embed)

        # ===================== KILLER VOTE =====================

        killers = [
            "Hannibal Lecter",
            "Dexter Morgan",
            "Joe Goldberg",
            "Zodiac Killer",
            "John Kramer",
            "Jack the Ripper",
            "Jason Voorhees",
            "Vaas Montenegro",
            "Michael Myers",
            "Annie Wilkes",
            "Judge Holden",
            "Anton Chigurh",
            "James Moriarty",
            "The Joker",
            "Norman Bates",
            "John Doe"
        ]

        killer_votes = {k: [] for k in killers}
        voters.clear()

        class KillerSelect(discord.ui.Select):
            def __init__(self):
                options = [discord.SelectOption(label=name) for name in killers]
                super().__init__(
                    placeholder="Select the killer",
                    options=options
                )

            async def callback(self, i: discord.Interaction):
                if participant_role not in i.user.roles:
                    await i.response.send_message(
                        "Only participants may vote.",
                        ephemeral=True
                    )
                    return

                if i.user.id in voters:
                    await i.response.send_message(
                        "You already voted. Votes cannot be changed.",
                        ephemeral=True
                    )
                    return

                voters.add(i.user.id)
                killer_votes[self.values[0]].append(i.user)

                await i.response.send_message(
                    f"🗳️ Your vote for **{self.values[0]}** has been recorded.",
                    ephemeral=True
                )

        class KillerView(discord.ui.View):
            def __init__(self):
                super().__init__(timeout=VOTE_DURATION)
                self.add_item(KillerSelect())

        embed = discord.Embed(
            title="🗳️ Final Vote",
            description=(
                "**Who is the killer?**\n\n"
                f"Voting ends in **5 minutes**.\n"
                f"Votes required to pass: **{MIN_VOTES}**"
            ),
            color=discord.Color.dark_red()
        )

        await interaction.followup.send(embed=embed, view=KillerView())
        await asyncio.sleep(VOTE_DURATION)

        # -------- KILLER RESULTS --------

        result_lines = []
        winners = []

        for name, users in killer_votes.items():
            if users:
                names = ", ".join(u.display_name for u in users)
                result_lines.append(f"**{name} ({len(users)}):** {names}")
                if len(users) >= MIN_VOTES:
                    winners.append(name)

        result_embed = discord.Embed(
            title="🗳️ Killer Vote Results",
            description="\n".join(result_lines) if result_lines else "No votes cast.",
            color=discord.Color.dark_red()
        )

        if not winners:
            result_embed.add_field(
                name="Result",
                value="❌ **Majority not reached for any candidate**",
                inline=False
            )
        else:
            result_embed.add_field(
                name="Result",
                value="✅ **Valid majority reached for:**\n" + "\n".join(winners),
                inline=False
            )

        await interaction.followup.send(embed=result_embed)

# ---------------- SETUP ----------------

async def setup(bot: commands.Bot):
    await bot.add_cog(Danganronpa(bot))
