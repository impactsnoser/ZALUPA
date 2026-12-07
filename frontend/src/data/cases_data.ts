/**
 * СГЕНЕРИРОВАНО из таблицы кейсов.
 *
 * Призы отсортированы по цене: rarity 1 — самый дешёвый и частый,
 * последний rarity — самый дорогой и редкий. Сумма весов = 10 000
 * (1 вес = 0,01% шанса). Фактический RTP считается по весам: у большинства
 * кейсов ~65%, у «Легендарного» ~92%, у «Бедного шейха» ~46%.
 * Эти же данные лежат в backend/cases_data.py — менять нужно синхронно,
 * иначе клиент и сервер разойдутся.
 */

export type CasePrize = {
  id: string;
  name: string;
  /** Стоимость приза в TON */
  value: number;
  /** Файл в public/prizes/ */
  image: string;
  /** Вес выпадения из 10 000 */
  weight: number;
  /** 1 — самый частый, чем больше, тем реже */
  rarity: number;
  /** "nothing" — проигрышный исход (крест), в инвентарь не добавляется */
  kind?: "nothing";
};

export type CaseDef = {
  id: string;
  title: string;
  price: number;
  /** Ключ палитры коробки из ui/GiftBox */
  box: string;
  /** Бесплатный кейс — ставка не списывается */
  free?: boolean;
  prizes: CasePrize[];
};

const RAW: { id: string; title: string; price: number; box: string; free?: boolean;
  prizes: [string, string, number, string, number, number, ("nothing" | undefined)?][] }[] = [
  {
    id: "daily", title: "Ежедневный", price: 0, box: "ice", free: true,
    prizes: [
      ["daily-ton-001", "0.01 TON", 0.01, "ton.png", 4000, 1],
      ["daily-ton-003", "0.03 TON", 0.03, "ton.png", 3000, 2],
      ["daily-bear", "Мишка", 0.15, "classic-bear.png", 1500, 3],
      ["daily-heart", "Сердце", 0.15, "classic-heart.png", 800, 4],
      ["daily-rose", "Роза", 0.25, "classic-rose.png", 600, 5],
      ["daily-gift", "Подарок", 0.5, "classic-gift.png", 99, 6],
      ["vicecream", "Vice Cream", 4.69, "vicecream.png", 1, 7],
    ],
  },
  {
    id: "freebie", title: "Бесплатный", price: 0, box: "ice", free: true,
    prizes: [
      ["free-ton-001", "0.01 TON", 0.01, "ton.png", 4500, 1],
      ["free-ton-003", "0.03 TON", 0.03, "ton.png", 3500, 2],
      ["free-bear", "Мишка", 0.15, "classic-bear.png", 1000, 3],
      ["free-rose", "Роза", 0.25, "classic-rose.png", 700, 4],
      ["free-heart", "Сердце", 0.15, "classic-heart.png", 298, 5],
      ["vicecream", "Vice Cream", 4.69, "vicecream.png", 2, 6],
    ],
  },
  {
    id: "farm", title: "ФАРМ", price: 0.1, box: "ice",
    prizes: [
      ["farm-nothing", "Ничего", 0, "cross.svg", 9860, 1, "nothing"],
      ["farm-vicecream", "Vice Cream", 4.69, "vicecream.png", 140, 2],
    ],
  },
  {
    id: "poor-sheikh", title: "Бедный шейх", price: 0.35, box: "gold",
    prizes: [
      ["sheikh-ton", "0.05 TON", 0.05, "ton.png", 100, 1],
      ["sheikh-bear", "Мишка", 0.15, "classic-bear.png", 8902, 2],
      ["sheikh-heart", "Сердце", 0.15, "classic-heart.png", 800, 3],
      ["sheikh-rose", "Роза", 0.25, "classic-rose.png", 150, 4],
      ["sheikh-rocket", "Ракета", 0.5, "classic-rocket.png", 20, 5],
      ["sheikh-champagne", "Шампанское", 0.5, "classic-champagne.png", 20, 6],
      ["sheikh-diamond", "Алмаз", 1.0, "classic-diamond.png", 4, 7],
      ["lunarsnake", "Lunar Snake", 4.77, "lunarsnake.png", 1, 8],
      ["bigyear", "Big Year", 4.82, "bigyear.png", 1, 9],
      ["candycane", "Candy Cane", 4.84, "candycane.png", 1, 10],
      ["finepen", "Fine Pen", 8.82, "finepen.png", 1, 11],
    ],
  },
  {
    id: "start", title: "Старт", price: 1, box: "ice",
    prizes: [
      ["start-bear", "Мишка", 0.15, "classic-bear.png", 1451, 1],
      ["start-heart", "Сердце", 0.15, "classic-heart.png", 1460, 2],
      ["start-rose", "Роза", 0.25, "classic-rose.png", 1200, 3],
      ["start-rocket", "Ракета", 0.5, "classic-rocket.png", 1950, 4],
      ["start-champagne", "Шампанское", 0.5, "classic-champagne.png", 1950, 5],
      ["start-diamond", "Алмаз", 1.0, "classic-diamond.png", 1500, 6],
      ["vicecream", "Vice Cream", 4.69, "vicecream.png", 299, 7],
      ["lunarsnake", "Lunar Snake", 4.77, "lunarsnake.png", 50, 8],
      ["bunnymuffin", "Bunny Muffin", 9.59, "bunnymuffin.png", 90, 9],
      ["mythmask", "Myth Mask", 10.9, "mythmask.png", 50, 10],
    ],
  },
  {
    id: "surprise", title: "КОЛЛЕКЦИОННЫЙ", price: 6, box: "ice",
    prizes: [
      ["vicecream", "Vice Cream", 4.69, "vicecream.png", 557, 1],
      ["poolfloat", "Pool Float", 4.73, "poolfloat.png", 515, 2],
      ["chillflame", "Chill Flame", 4.77, "chillflame.png", 476, 3],
      ["lunarsnake", "Lunar Snake", 4.77, "lunarsnake.png", 476, 4],
      ["instantramen", "Instant Ramen", 4.78, "instantramen.png", 466, 5],
      ["lolpop", "Lol Pop", 4.78, "lolpop.png", 466, 6],
      ["icecream", "Ice Cream", 4.79, "icecream.png", 457, 7],
      ["bigyear", "Big Year", 4.82, "bigyear.png", 430, 8],
      ["snakebox", "Snake Box", 4.82, "snakebox.png", 430, 9],
      ["whipcupcake", "Whip Cupcake", 4.83, "whipcupcake.png", 422, 10],
      ["candycane", "Candy Cane", 4.84, "candycane.png", 414, 11],
      ["xmasstocking", "Xmas Stocking", 4.85, "xmasstocking.png", 405, 12],
      ["easteregg", "Easter Egg", 4.9, "easteregg.png", 367, 13],
      ["miragelamp", "Mirage Lamp", 4.9, "miragelamp.png", 367, 14],
      ["petsnake", "Pet Snake", 4.9, "petsnake.png", 367, 15],
      ["jesterhat", "Jester Hat", 5.0, "jesterhat.png", 300, 16],
      ["happybrownie", "Happy Brownie", 5.09, "happybrownie.png", 251, 17],
      ["holidaydrink", "Holiday Drink", 5.14, "holidaydrink.png", 227, 18],
      ["freshsocks", "Fresh Socks", 5.19, "freshsocks.png", 205, 19],
      ["starnotepad", "Star Notepad", 5.2, "starnotepad.png", 201, 20],
      ["victorymedal", "Victory Medal", 5.2, "victorymedal.png", 201, 21],
      ["hypnolollipop", "Hypno Lollipop", 5.24, "hypnolollipop.png", 186, 22],
      ["tamagadget", "Tama Gadget", 5.24, "tamagadget.png", 186, 23],
      ["moodpack", "Mood Pack", 5.25, "moodpack.png", 182, 24],
      ["jackinthebox", "Jack-in-the-Box", 5.29, "jackinthebox.png", 168, 25],
      ["timelessbook", "Timeless Book", 5.47, "timelessbook.png", 117, 26],
      ["stellarrocket", "Stellar Rocket", 5.5, "stellarrocket.png", 110, 27],
      ["spicedwine", "Spiced Wine", 5.55, "spicedwine.png", 100, 28],
      ["moneypot", "Money Pot", 5.58, "moneypot.png", 94, 29],
      ["gingercookie", "Ginger Cookie", 5.6, "gingercookie.png", 90, 30],
      ["bdaycandle", "B-Day Candle", 5.61, "bdaycandle.png", 89, 31],
      ["winterwreath", "Winter Wreath", 5.64, "winterwreath.png", 84, 32],
      ["prettyposy", "Pretty Posy", 5.69, "prettyposy.png", 76, 33],
      ["moussecake", "Mousse Cake", 5.7, "moussecake.png", 74, 34],
      ["partysparkler", "Party Sparkler", 5.7, "partysparkler.png", 74, 35],
      ["hexpot", "Hex Pot", 5.71, "hexpot.png", 73, 36],
      ["cloverpin", "Clover Pin", 5.81, "cloverpin.png", 59, 37],
      ["homemadecake", "Homemade Cake", 5.89, "homemadecake.png", 51, 38],
      ["deskcalendar", "Desk Calendar", 6.02, "deskcalendar.png", 39, 39],
      ["cookieheart", "Cookie Heart", 6.1, "cookieheart.png", 33, 40],
      ["restlessjar", "Restless Jar", 6.1, "restlessjar.png", 33, 41],
      ["bowtie", "Bow Tie", 6.3, "bowtie.png", 22, 42],
      ["springbasket", "Spring Basket", 6.34, "springbasket.png", 21, 43],
      ["witchhat", "Witch Hat", 6.34, "witchhat.png", 21, 44],
      ["swagbag", "Swag Bag", 6.52, "swagbag.png", 14, 45],
      ["evileye", "Evil Eye", 9.31, "evileye.png", 1, 46],
      ["snowmittens", "Snow Mittens", 9.49, "snowmittens.png", 1, 47],
      ["bunnymuffin", "Bunny Muffin", 9.59, "bunnymuffin.png", 1, 48],
      ["lovepotion", "Love Potion", 17.4, "lovepotion.png", 1, 49],
    ],
  },
  {
    id: "newyear", title: "Новогодний", price: 12, box: "gold",
    prizes: [
      ["candycane", "Candy Cane", 4.84, "candycane.png", 1180, 1],
      ["xmasstocking", "Xmas Stocking", 4.85, "xmasstocking.png", 1150, 2],
      ["holidaydrink", "Holiday Drink", 5.14, "holidaydrink.png", 800, 3],
      ["freshsocks", "Fresh Socks", 5.19, "freshsocks.png", 800, 4],
      ["spicedwine", "Spiced Wine", 5.55, "spicedwine.png", 750, 5],
      ["gingercookie", "Ginger Cookie", 5.6, "gingercookie.png", 750, 6],
      ["bdaycandle", "B-Day Candle", 5.61, "bdaycandle.png", 700, 7],
      ["winterwreath", "Winter Wreath", 5.64, "winterwreath.png", 700, 8],
      ["partysparkler", "Party Sparkler", 5.7, "partysparkler.png", 700, 9],
      ["deskcalendar", "Desk Calendar", 6.02, "deskcalendar.png", 500, 10],
      ["bowtie", "Bow Tie", 6.3, "bowtie.png", 400, 11],
      ["snowglobe", "Snow Globe", 8.1, "snowglobe.png", 300, 12],
      ["santahat", "Santa Hat", 8.4, "santahat.png", 250, 13],
      ["joyfulbundle", "Joyful Bundle", 9.23, "joyfulbundle.png", 150, 14],
      ["snowmittens", "Snow Mittens", 9.49, "snowmittens.png", 150, 15],
      ["sleighbell", "Sleigh Bell", 10.5, "sleighbell.png", 100, 16],
      ["hangingstar", "Hanging Star", 10.8, "hangingstar.png", 50, 17],
      ["jinglebells", "Jingle Bells", 10.9, "jinglebells.png", 50, 18],
      ["voodoodoll", "Voodoo Doll", 42.8, "voodoodoll.png", 180, 19],
      ["nekohelmet", "Neko Helmet", 43.2, "nekohelmet.png", 150, 20],
      ["bondedring", "Bonded Ring", 47.7, "bondedring.png", 190, 21],
    ],
  },
  {
    id: "collect", title: "НАЧАЛО ПАМПА", price: 33, box: "ember",
    prizes: [
      ["jellybunny", "Jelly Bunny", 10.0, "jellybunny.png", 309, 1],
      ["berrybox", "Berry Box", 10.3, "berrybox.png", 305, 2],
      ["sleighbell", "Sleigh Bell", 10.5, "sleighbell.png", 304, 3],
      ["tophat", "Top Hat", 10.7, "tophat.png", 304, 4],
      ["hangingstar", "Hanging Star", 10.8, "hangingstar.png", 303, 5],
      ["jinglebells", "Jingle Bells", 10.9, "jinglebells.png", 304, 6],
      ["mythmask", "Myth Mask", 10.9, "mythmask.png", 304, 7],
      ["sakuraflower", "Sakura Flower", 11.9, "sakuraflower.png", 300, 8],
      ["lovecandle", "Love Candle", 12.5, "lovecandle.png", 297, 9],
      ["madpumpkin", "Mad Pumpkin", 12.9, "madpumpkin.png", 296, 10],
      ["skullflower", "Skull Flower", 13.2, "skullflower.png", 295, 11],
      ["flyingbroom", "Flying Broom", 13.7, "flyingbroom.png", 293, 12],
      ["valentinebox", "Valentine Box", 14.3, "valentinebox.png", 291, 13],
      ["recordplayer", "Record Player", 14.4, "recordplayer.png", 291, 14],
      ["crystalball", "Crystal Ball", 14.7, "crystalball.png", 290, 15],
      ["luckylocket", "Lucky Locket", 14.9, "luckylocket.png", 290, 16],
      ["snoopcigar", "Snoop Cigar", 17.3, "snoopcigar.png", 283, 17],
      ["lovepotion", "Love Potion", 17.4, "lovepotion.png", 283, 18],
      ["ionicdryer", "Ionic Dryer", 17.6, "ionicdryer.png", 282, 19],
      ["ufcstrike", "UFC Strike", 19.3, "ufcstrike.png", 278, 20],
      ["trappedheart", "Trapped Heart", 19.9, "trappedheart.png", 277, 21],
      ["skystilettos", "Sky Stilettos", 24.2, "skystilettos.png", 269, 22],
      ["cupidcharm", "Cupid Charm", 25.5, "cupidcharm.png", 267, 23],
      ["blingbinky", "Bling Binky", 28.9, "blingbinky.png", 262, 24],
      ["khabibspapakha", "Khabib's Papakha", 30.0, "khabibspapakha.png", 260, 25],
      ["eternalrose", "Eternal Rose", 30.8, "eternalrose.png", 259, 26],
      ["rarebird", "Rare Bird", 31.0, "rarebird.png", 259, 27],
      ["electricskull", "Electric Skull", 32.3, "electricskull.png", 258, 28],
      ["genielamp", "Genie Lamp", 37.8, "genielamp.png", 251, 29],
      ["signetring", "Signet Ring", 38.6, "signetring.png", 251, 30],
      ["diamondring", "Diamond Ring", 39.0, "diamondring.png", 250, 31],
      ["toybear", "Toy Bear", 39.8, "toybear.png", 249, 32],
      ["voodoodoll", "Voodoo Doll", 42.8, "voodoodoll.png", 247, 33],
      ["nekohelmet", "Neko Helmet", 43.2, "nekohelmet.png", 246, 34],
      ["vintagecigar", "Vintage Cigar", 45.4, "vintagecigar.png", 245, 35],
      ["bondedring", "Bonded Ring", 47.7, "bondedring.png", 243, 36],
      ["swisswatch", "Swiss Watch", 65.6, "swisswatch.png", 5, 37],
    ],
  },
  {
    id: "steel", title: "Стальной", price: 90, box: "steel",
    prizes: [
      ["sharptongue", "Sharp Tongue", 51.4, "sharptongue.png", 4597, 1],
      ["kissedfrog", "Kissed Frog", 55.6, "kissedfrog.png", 2700, 2],
      ["swisswatch", "Swiss Watch", 65.6, "swisswatch.png", 1080, 3],
      ["magicpotion", "Magic Potion", 67.4, "magicpotion.png", 540, 4],
      ["gemsignet", "Gem Signet", 72.4, "gemsignet.png", 338, 5],
      ["minioscar", "Mini Oscar", 75.0, "minioscar.png", 203, 6],
      ["lowrider", "Low Rider", 79.5, "lowrider.png", 135, 7],
      ["artisanbrick", "Artisan Brick", 80.5, "artisanbrick.png", 108, 8],
      ["iongem", "Ion Gem", 81.9, "iongem.png", 81, 9],
      ["perfumebottle", "Perfume Bottle", 90.8, "perfumebottle.png", 81, 10],
      ["westsidesign", "Westside Sign", 126.4, "westsidesign.png", 54, 11],
      ["mightyarm", "Mighty Arm", 128.5, "mightyarm.png", 34, 12],
      ["nailbracelet", "Nail Bracelet", 140.7, "nailbracelet.png", 20, 13],
      ["astralshard", "Astral Shard", 142.8, "astralshard.png", 11, 14],
      ["lootbag", "Loot Bag", 143.5, "lootbag.png", 7, 15],
      ["durovsglasses", "Durov's Glasses", 148.6, "durovsglasses.png", 6, 16],
      ["heroichelmet", "Heroic Helmet", 186.9, "heroichelmet.png", 5, 17],
    ],
  },
  {
    id: "exclusive", title: "Эксклюзив", price: 140, box: "plum",
    prizes: [
      ["sharptongue", "Sharp Tongue", 51.4, "sharptongue.png", 753, 1],
      ["kissedfrog", "Kissed Frog", 55.6, "kissedfrog.png", 732, 2],
      ["swisswatch", "Swiss Watch", 65.6, "swisswatch.png", 693, 3],
      ["magicpotion", "Magic Potion", 67.4, "magicpotion.png", 687, 4],
      ["gemsignet", "Gem Signet", 72.4, "gemsignet.png", 670, 5],
      ["minioscar", "Mini Oscar", 75.0, "minioscar.png", 663, 6],
      ["lowrider", "Low Rider", 79.5, "lowrider.png", 650, 7],
      ["artisanbrick", "Artisan Brick", 80.5, "artisanbrick.png", 647, 8],
      ["iongem", "Ion Gem", 81.9, "iongem.png", 643, 9],
      ["perfumebottle", "Perfume Bottle", 90.8, "perfumebottle.png", 622, 10],
      ["westsidesign", "Westside Sign", 126.4, "westsidesign.png", 556, 11],
      ["mightyarm", "Mighty Arm", 128.5, "mightyarm.png", 553, 12],
      ["nailbracelet", "Nail Bracelet", 140.7, "nailbracelet.png", 537, 13],
      ["astralshard", "Astral Shard", 142.8, "astralshard.png", 534, 14],
      ["lootbag", "Loot Bag", 143.5, "lootbag.png", 533, 15],
      ["durovsglasses", "Durov's Glasses", 148.6, "durovsglasses.png", 527, 16],
    ],
  },
  {
    id: "space", title: "Космос", price: 250, box: "plum",
    prizes: [
      ["astralshard", "Astral Shard", 142.8, "astralshard.png", 4500, 1],
      ["lootbag", "Loot Bag", 143.5, "lootbag.png", 2000, 2],
      ["durovsglasses", "Durov's Glasses", 148.6, "durovsglasses.png", 1500, 3],
      ["heroichelmet", "Heroic Helmet", 186.9, "heroichelmet.png", 1200, 4],
      ["preciouspeach", "Precious Peach", 275.4, "preciouspeach.png", 400, 5],
      ["scaredcat", "Scared Cat", 289.7, "scaredcat.png", 250, 6],
      ["durovscap", "Durov's Cap", 428.4, "durovscap.png", 100, 7],
      ["resistancedog", "Resistance Dog", 524.3, "resistancedog.png", 50, 8],
    ],
  },
  {
    id: "legend", title: "Легендарный", price: 2300, box: "gold",
    prizes: [
      ["intelligencecup", "Intelligence Cup", 1020.0, "intelligencecup.png", 3228, 1],
      ["algorithmcup", "Algorithm Cup", 1505.0, "algorithmcup.png", 2716, 2],
      ["heartlocket", "Heart Locket", 1550.0, "heartlocket.png", 2681, 3],
      ["plushpepe", "Plush Pepe", 6999.0, "plushpepe.png", 1375, 4],
    ],
  },
];

export const CASES: CaseDef[] = RAW.map((raw) => ({
  id: raw.id,
  title: raw.title,
  price: raw.price,
  box: raw.box,
  free: raw.free,
  prizes: raw.prizes.map(([id, name, value, image, weight, rarity, kind]) => ({
    id, name, value, image, weight, rarity, kind,
  })),
}));
