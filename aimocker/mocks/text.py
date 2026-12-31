"""文本模型服务"""

from __future__ import annotations

import json
import random
import time
from typing import TYPE_CHECKING

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from uuid_utils import uuid7

from aimocker.mocks.base import BaseMock
from aimocker.utils import (
    Json,
    estimate_tokens,
    mock_text,
    merge_output,
    prompt_from,
    read_body,
    sse_response,
    text_from_blocks,
)

if TYPE_CHECKING:
    from aimocker.config import Settings, TextConfig


def words(text: str) -> tuple[str, ...]:
    """拆分空格分隔的词串。"""
    return tuple(text.split())


def prompt_tokens(data: Json) -> int:
    """估算请求 token 数，含消息结构开销。"""
    parts: list[str] = []
    system = data.get("system")
    if isinstance(system, str):
        parts.append(system)
    elif isinstance(system, list):
        parts.append(text_from_blocks(system))
    msgs = data.get("messages")
    count = 0
    if isinstance(msgs, list):
        for m in msgs:
            if not isinstance(m, dict):
                continue
            count += 1
            content = m.get("content")
            parts.append(
                content if isinstance(content, str) else text_from_blocks(content) if isinstance(content, list) else ""
            )
    if not count:
        parts.append(prompt_from(data))
        count = 1
    return sum(estimate_tokens(p) for p in parts) + 4 * count + 2


# 英文词库按词性拆分

EN_NOUNS = words(
    "night rain dusk dawn morning evening midnight noon afternoon twilight "
    "sunrise sunset street avenue alley boulevard sidewalk crossing corner square "
    "plaza lane road path trail store shop market stall counter "
    "shelf aisle window door gate entrance exit porch clerk customer "
    "stranger neighbor traveler driver passenger visitor guard host guest coin "
    "bill wallet ticket receipt newspaper magazine letter map notebook envelope "
    "postcard camera monitor screen keyboard phone radio speaker cable switch "
    "button dial lever shadow light lamp lantern candle glow reflection "
    "silhouette haze beam spark flame glass mirror frame curtain shade "
    "roof wall floor stair railing ceiling pillar city town village "
    "harbor station airport bridge tunnel riverside suburb district block mountain "
    "forest garden field valley desert coast island lake pond hill "
    "cliff peak riverbank hillside rooftop doorway hallway staircase pavement curb "
    "driveway courtyard storm wind breeze thunder lightning fog mist snow "
    "frost hail cloud shower drizzle memory dream story chapter scene "
    "shot angle sequence montage plot theme draft voice whisper echo "
    "silence sound rhythm melody pulse signal tone note chord hum "
    "office corridor elevator lobby room basement attic kitchen balcony bathroom "
    "bedroom clock watch calendar journal folder archive record label stamp "
    "ledger index engine machine device circuit robot server console terminal "
    "socket wire chip battery actor director writer painter singer dancer "
    "player audience critic producer crew conflict twist suspense ending opening "
    "dialogue action motion gesture expression future past present moment second "
    "minute hour weekday weekend season century decade summer winter autumn "
    "spring starlight moonlight sunlight skyline horizon cargo parcel crate barrel "
    "basket bottle cup plate bowl spoon fork knife pan pot "
    "table chair desk bench carpet rug blanket pillow quilt sheet "
    "mattress wardrobe book page cover spine ink pencil eraser bookmark "
    "text title caption footnote train bus tram taxi carriage ferry "
    "yacht bicycle scooter motorcycle truck van tower castle temple museum "
    "library theater gallery cinema stadium arena coffee tea soup bread "
    "sugar salt pepper spice honey wine juice water milk coat "
    "scarf glove hat boot shoe bag strap zipper pocket sleeve "
    "collar eye hand face hair shoulder heartbeat breath skin finger "
    "wrist ankle knee hope fear doubt joy sorrow anger pride "
    "regret curiosity relief envy courage data code script packet byte "
    "antenna menu cursor pixel program database protocol labor trade price "
    "debt rent wage budget profit tax invoice merchant bargain dock "
    "pier quay buoy anchor vessel sail oar mast deck cabin "
    "petal leaf branch trunk root seed soil moss stone pebble "
    "gravel fern vine bird cat dog fox wolf owl crow "
    "fish whale dolphin butterfly moth bee spider crowd choir orchestra "
    "drum piano violin trumpet flute guitar harp cello furniture appliance "
    "utensil container package luggage briefcase paper cardboard plastic metal wood "
    "marble granite copper bronze silver gold circle triangle rectangle curve "
    "line dot stripe pattern texture glassware porcelain cutlery linen cotton "
    "wool silk leather rubber meeting conference workshop lecture seminar interview "
    "rehearsal performance exhibition festival ceremony wedding birthday holiday vacation trip "
    "journey weather climate temperature humidity pressure forecast question answer reason "
    "excuse promise rumor secret legend myth fable health illness medicine "
    "remedy therapy exercise diet sleep rest fatigue school classroom campus "
    "teacher student professor scholar researcher hospital clinic doctor nurse patient "
    "pharmacy surgery bank account balance deposit loan interest currency exchange "
    "headline article column essay poem novel biography review photograph portrait "
    "landscape poster drawing sketch painting sculpture neighborhood community society culture "
    "tradition custom habit ritual tool hammer screwdriver wrench saw drill "
    "nail bolt hinge lock key lawn hedge fence greenhouse flowerbed "
    "fountain statue gear wheel axle pulley valve piston turbine smoke "
    "steam vapor dust ash ember soot outline profile contour edge "
    "border margin entry item detail factor aspect result effect cause "
    "purpose opinion view belief theory hypothesis conclusion evidence clue accent "
    "dialect phrase sentence paragraph vocabulary frequency wavelength amplitude voltage current "
    "clearing wooded grove orchid daisy rose lily tulip coffeehouse bookstore "
    "bakery butcher florist laundry traffic jam sign post route detour "
    "boarding pass tag coupon saver wallpaper icon widget shortcut routine "
    "nap snack "
    "cafe diner buffet recipe ingredient dough crust pastry biscuit "
    "croissant noodle dumpling stew broth sauce vinegar oil butter "
    "cream cheese yogurt curry peppercorn cinnamon vanilla ginger garlic "
    "onion carrot potato tomato cucumber cabbage spinach mushroom pumpkin "
    "almond peanut walnut sesame chili tofu omelette pancake waffle "
    "cereal oatmeal dessert pudding candy chocolate caramel syrup jelly "
    "mint lemonade espresso latte cappuccino smoothie soda flask kettle "
    "thermos chopstick straw napkin apron falcon eagle hawk sparrow "
    "swallow penguin pelican heron stork peacock parrot canary finch "
    "robin lizard turtle tortoise snake frog toad salamander crocodile "
    "shark octopus squid crab lobster shrimp coral jellyfish hedgehog "
    "rabbit deer moose elk bison camel llama donkey mule "
    "goat sheep lamb piglet calf pony stallion kitten puppy "
    "ant beetle cricket grasshopper dragonfly ladybug snail worm laptop "
    "scanner modem firewall cluster dataset parameter tensor embedding overhead "
    "throughput cache buffer thread snapshot benchmark codebase repository commit "
    "deployment release rollback patch binary compiler runtime framework module "
    "plugin template viewport bandwidth architect plumber electrician carpenter mason "
    "welder barber tailor gardener farmer fisher hunter miner sailor "
    "pilot conductor mechanic technician analyst designer curator librarian archivist "
    "accountant auditor broker cashier courier attendant usher narrator apprentice "
    "intern volunteer referee coach captain teammate opponent spectator satellite "
    "telescope microscope radar sonar compass sextant thermometer barometer gyroscope "
    "magnet prism lens laser transistor capacitor resistor semiconductor crystal "
    "alloy polymer ceramic composite concrete asphalt plaster plywood fiberglass "
    "resin enamel lacquer varnish pigment dye canvas parchment tapestry "
    "mosaic mural engraving etching bust pedestal easel palette runway "
    "hangar concourse turnstile escalator freight locomotive wagon tramway subway "
    "overpass underpass crosswalk roundabout junction intersection curbstone gutter drain "
    "manhole lamppost billboard signboard kiosk booth warehouse depot dockyard "
    "silo foundry mill refinery plant studio atelier harmony tempo "
    "cadence chorus verse refrain ballad anthem lullaby symphony concerto "
    "sonata prelude interlude crescendo vibrato accordion banjo mandolin ukulele "
    "harmonica clarinet saxophone oboe bassoon tuba timpani cymbal marimba "
    "xylophone synthesizer sampler amplifier mixer microphone headphone inkwell quill "
    "typewriter shorthand transcript memo bulletin circular manifest voucher treaty "
    "charter statute clause amendment ballot referendum census registry glossary "
    "appendix bibliography "
)

EN_VERBS = words(
    "turn open close see hear feel wait leave return smile "
    "whisper drift fade glow tremble wander gather scatter unfold settle "
    "rise fall break mend chase hide reveal trace carve burn "
    "freeze melt flow spin pause listen speak call answer remember "
    "forget dream wake breathe walk run climb descend reach hold "
    "release push pull carry drop lift catch throw follow lead "
    "meet begin end change remain become seem appear vanish echo "
    "ripple flicker hover circle cross enter exit observe describe record "
    "render outline signal measure calculate compare connect resolve compose arrange "
    "design build repair search find lose keep give take send "
    "receive arrive depart approach retreat repeat continue stop start watch "
    "notice wonder imagine believe doubt trust hope fear glance stare "
    "blink nod shake bend stretch lean rest sleep knock tap "
    "scrape rub wipe wash dry fold tie unlock stumble slip "
    "slide roll swing sway bounce float sink grow bloom wither "
    "ripen rot sprout root shout murmur argue explain confirm deny "
    "promise refuse borrow lend spend earn save trade exchange deliver "
    "paint sketch draw weave stitch knit sew guide direct steer "
    "escort accompany surround embrace fill empty drain pour spill splash "
    "soak steam boil dim brighten darken soften harden tighten loosen "
    "widen underline mark highlight sort filter pack unpack stack dwell "
    "linger halt hasten hurry dash stray roam clang clatter rustle "
    "crackle hiss rumble roar approve reject accept ignore overlook survive "
    "endure claim admit confess suggest propose demand request inspect examine "
    "scan study learn teach train practice translate summarize quote revise "
    "edit publish print photograph frame crop mount exhibit display sweep "
    "mop polish dust scrub rinse wring iron plant prune water "
    "harvest sow plow charge discharge install update configure reboot sync "
    "compress expand encrypt decode index link share negotiate agree disagree "
    "compromise celebrate mourn comfort encourage reassure warn hesitate decide choose "
    "select prefer swerve brake accelerate park reverse board embark land "
    "dock anchor sail wilt germinate mutter ramble chatter converse debate "
    "shiver sweat sigh yawn cough sneeze clasp grip grasp clutch "
    "bow kneel stand sit lie crouch peek gaze squint wink "
    "rent lease purchase "
    "amble stroll stride march tiptoe trudge shuffle jog sprint "
    "hop leap vault dive duck dodge skid glide coast "
    "cruise orbit rotate revolve twirl flip tumble somersault collect "
    "assemble disperse distribute classify categorize label tag bundle wrap "
    "unwrap seal unseal fasten hook latch bolt weld solder "
    "glue paste clamp pin nail screw sip gulp nibble "
    "chew crunch swallow taste savor season sprinkle knead whisk "
    "stir simmer roast bake grill fry poach marinate garnish "
    "slice dice peel grate mash strain glimpse audit verify "
    "validate authenticate decrypt hash encode parse compile rasterize quantize "
    "calibrate optimize throttle batch stream buffer queue flush stammer "
    "stutter exclaim declare announce recite narrate paraphrase abbreviate spell "
    "punctuate caption subtitle transcribe interpret console soothe tease flatter "
    "apologize forgive thank bless congratulate grieve rejoice cheer boo "
    "applaud ignite extinguish smother sparkle glimmer shimmer glisten dazzle "
    "blur sharpen focus redden pale invent discover explore survey "
    "sample estimate approximate infer deduce prove disprove contradict withdraw "
    "surrender invade defend attack shield ambush capture rescue bob "
    "dip wobble jiggle wiggle shudder twitch flinch recoil curl "
    "uncurl clench unclench download uninstall unmount format partition clone "
    "fork merge rebase "
)

EN_ADJS = words(
    "silent quiet distant hidden fragile hollow bitter gentle sudden ancient "
    "modern empty crowded cold warm bright dim sharp soft heavy "
    "light narrow wide deep shallow slow fast strange familiar broken "
    "whole pale dark golden silver crimson green blue grey restless "
    "still calm wild tender cruel honest secret open closed first "
    "last young old new worn clean rough smooth sweet electric "
    "digital analog frozen burning drifting fading glowing endless brief vivid "
    "faint dense sparse humid dry dusty polished crooked straight steep "
    "flat shadowy luminous amber ivory bronze copper rusty violet indigo "
    "scarlet emerald azure beige ochre tidy messy cluttered spacious cramped "
    "cozy bleak gloomy sunny misty rainy snowy windy cloudy starry "
    "curious cautious eager weary lonely hopeful anxious precise vague subtle "
    "obvious plain ornate elegant elastic rigid brittle sturdy flimsy solid "
    "noisy deafening muffled aromatic stale fresh sour spicy savory timeless "
    "fleeting gradual abrupt steady urban rural coastal inland northern southern "
    "wooden metallic glassy paper thin thick tall short low high "
    "broad slim slender plump round oval rectangular circular triangular square "
    "cool chilly freezing scorching mild temperate shady sunlit moonlit shadowed "
    "dazzling loud harsh mellow shrill coarse grainy slippery sticky gritty "
    "velvety uneven level tilted sloping vertical horizontal colorless colorful faded "
    "muted pastel neon neat orderly disorderly chaotic systematic patient impatient "
    "careless attentive alert drowsy serious playful solemn cheerful content generous "
    "selfish humble arrogant sincere insincere brave timid bold shy confident "
    "uncertain clever foolish wise naive shrewd wealthy poor modest luxurious "
    "expensive simple complex straightforward intricate common rare unique ordinary extraordinary "
    "temporary permanent lasting visible invisible transparent opaque translucent edible bland "
    "salty foreign local global domestic early late prompt delayed overdue "
    "punctual nearby faraway remote isolated accessible cotton woolen silk linen "
    "leather chilled heated steaming boiling lukewarm rotten ripe unripe moldy "
    "awake asleep tired energetic sleepy lively friendly hostile polite rude "
    "durable delicate robust significant trivial crucial minor major pleasant unpleasant "
    "agreeable annoying delightful mysterious puzzling clear romantic realistic idealistic practical "
    "traditional contemporary vintage futuristic aggressive peaceful defensive offensive "
    "crisp crunchy chewy juicy fluffy creamy buttery zesty tangy "
    "smoky burnt caramelized fermented pickled candied glazed starlit hazy "
    "overcast drizzly torrential breezy gusty frosty sultry frigid handmade "
    "mass-produced recycled biodegradable disposable refillable reusable washable foldable adjustable "
    "modular matte glossy sheer iridescent fluorescent phosphorescent pearlescent powdery "
    "crystalline airy compact portable lightweight streamlined aerodynamic ergonomic symmetrical "
    "asymmetrical tapered jagged serrated melodic dissonant rhythmic percussive resonant "
    "echoing amplified candid tactful blunt witty sarcastic earnest mischievous "
    "sulky grumpy serene jittery plausible credible dubious debatable contentious "
    "unanimous provisional definitive exhaustive cursory archaic nostalgic avant-garde mainstream "
    "niche ubiquitous scarce abundant resilient volatile stable erratic sporadic "
    "intermittent simultaneous sequential indoor outdoor suburban metropolitan provincial cosmopolitan "
    "nomadic sedentary unmarked unsigned anonymous pseudonymous encrypted compressed archived "
    "obsolete deprecated "
)

EN_ADVS = words(
    "softly slowly quietly suddenly gently carefully barely almost always never "
    "often seldom again still already soon later now then here "
    "there somewhere nowhere everywhere forward backward upward downward inside outside "
    "together apart indeed perhaps maybe surely hardly nearly quite rather "
    "very truly simply briefly faintly sharply warmly coldly calmly wildly "
    "eagerly wearily cautiously boldly steadily abruptly gradually silently loudly clearly "
    "vaguely deeply lightly tightly loosely smoothly clumsily gracefully awkwardly patiently "
    "rashly yesterday tomorrow tonight today once twice daily weekly meanwhile "
    "afterwards beforehand elsewhere otherwise instead reluctantly willingly secretly openly frankly "
    "quickly swiftly promptly briskly neatly tidily messily sloppily brightly dimly "
    "darkly heavily strongly weakly firmly roughly approximately exactly precisely mostly "
    "mainly largely partly wholly rarely frequently regularly occasionally ever somehow "
    "somewhat anyhow anyway actually really practically extremely incredibly remarkably unusually "
    "especially particularly notably chiefly eventually finally ultimately immediately instantly deliberately "
    "intentionally accidentally happily sadly angrily proudly humbly shyly fearlessly nervously "
    "nearby afar close far leftward rightward inward outward above below "
    "overhead underneath alongside across over under during throughout therefore thus "
    "hence consequently however nevertheless likewise similarly "
    "absentmindedly aimlessly anxiously apologetically apprehensively ardently bashfully blissfully breathlessly "
    "casually cheerfully consistently continually convincingly courteously coyly decisively delicately "
    "desperately diligently discreetly drowsily earnestly effortlessly elegantly emphatically endlessly "
    "energetically enthusiastically evidently explicitly feverishly fiercely fondly frantically generously "
    "gingerly gratefully habitually hastily heartily helplessly honestly hopefully hurriedly "
    "impatiently impulsively incidentally indignantly insistently instinctively intently involuntarily joyfully "
    "lazily leisurely loyally mechanically methodically mildly mournfully mysteriously naturally "
    "nonchalantly obediently obsessively oddly offensively optimistically passively pensively persistently "
    "playfully politely ponderously predictably randomly readily regretfully respectfully restlessly "
    "rhythmically rigidly ruefully sarcastically serenely sheepishly skillfully sleepily sluggishly "
    "smugly sparingly spontaneously sternly stubbornly subtly sulkily suspiciously sympathetically "
    "tactfully tenderly thoughtfully tirelessly tremulously triumphantly uneasily uniformly urgently "
    "vigorously virtuously warily wholeheartedly wistfully wryly "
)

EN_DETS = words(
    "the a this that each every some any another one its their his her my your our such either neither "
    "no both several many few all most enough "
)

EN_PREPS = words(
    "in on under beside beyond across through behind near above "
    "below between among within without toward against along around onto "
    "off upon underneath throughout despite past about besides regarding until "
    "during before after beneath atop amid amidst nearby opposite versus "
    "unlike plus minus via per concerning including excluding inside outside "
    "upstairs downstairs from into out "
    "aboard considering following pending given except alongside amongst "
)

EN_CONJS = words(
    "and or but nor if when while because though as "
    "so yet unless since whereas although after before until whenever "
    "wherever whether therefore however moreover furthermore nevertheless "
    "versus plus with "
)


# 中文词库按词性拆分

ZH_NOUNS = words(
    "夜色 街灯 雨声 窗台 巷口 微风 晨雾 站台 走廊 路灯 "
    "屋檐 河岸 天台 屏幕 键盘 影子 站牌 便利店 咖啡馆 广场 "
    "铁轨 隧道 码头 山脊 田野 街角 橱窗 玻璃 水洼 车流 "
    "人潮 回声 光线 尘埃 霓虹 楼梯 铁门 长椅 月台 门厅 "
    "旧报纸 收据 票据 报纸 地图 笔记本 相机 镜头 手表 台灯 "
    "树干 枝叶 花瓣 苔藓 石子 沙砾 溪流 瀑布 湖泊 海湾 "
    "云层 星光 月色 霜花 雪粒 雷声 闪电 露水 彩虹 霞光 "
    "书桌 木椅 衣柜 书架 地毯 窗帘 床单 枕头 毛毯 镜子 "
    "茶杯 瓷碗 汤勺 餐盘 钥匙 门锁 信封 邮票 明信片 书签 "
    "列车 公交车 渡轮 货船 自行车 车道 桥梁 天桥 地下通道 医院 "
    "学校 图书馆 剧院 画廊 银行 邮局 公园 菜市场 书店 电流 "
    "信号 代码 数据 天线 电池 芯片 按钮 指示灯 呼吸 心跳 "
    "脚步 目光 指尖 侧脸 背影 笑容 叹息 低语 记忆 梦境 "
    "故事 章节 片段 悬念 结局 序章 对话 念头 清晨 午后 "
    "黄昏 深夜 周末 季节 冬天 夏日 雨夜 晴天 石阶 石桥 "
    "木桥 长廊 庭院 花园 草坪 花坛 喷泉 雕塑 围墙 栅栏 "
    "屋脊 瓦片 砖墙 梁柱 门框 门槛 窗框 窗棂 梳妆台 茶几 "
    "沙发 餐桌 灶台 水槽 冰箱 烤箱 微波炉 毛巾 牙刷 牙膏 "
    "香皂 梳子 剃须刀 浴缸 淋浴 浴帘 拖鞋 围巾 手套 帽子 "
    "外套 大衣 风衣 衬衫 毛衣 裙子 裤子 皮鞋 布鞋 雨靴 "
    "背包 手提包 钱包 腰带 纽扣 拉链 口袋 米饭 面条 馒头 "
    "包子 饺子 汤圆 粥 汤 炒菜 凉菜 苹果 梨 香蕉 "
    "橘子 葡萄 西瓜 草莓 桃子 樱桃 柠檬 咖啡 绿茶 红茶 "
    "果汁 牛奶 豆浆 啤酒 米酒 清水 冰水 街巷 胡同 弄堂 "
    "大道 环路 高架 十字路口 红绿灯 斑马线 人行道 车站 机场 候机厅 "
    "登机口 行李箱 车票 船票 机票 候车室 老师 学生 医生 护士 "
    "警察 消防员 司机 售票员 店员 顾客 作家 画家 歌手 演员 "
    "导演 摄影师 记者 编辑 律师 工程师 父亲 母亲 孩子 老人 "
    "朋友 邻居 陌生人 路人 同事 同伴 情绪 感受 心情 希望 "
    "失望 快乐 忧愁 愤怒 平静 惊讶 勇气 信心 怀疑 耐心 "
    "温柔 冷漠 诚实 秘密 谣言 承诺 时间 时刻 钟点 秒钟 "
    "分钟 小时 星期 月份 年份 世纪 春天 秋天 寒风 暴雨 "
    "细雨 大雪 冰雹 浓雾 薄霜 闷热 山峰 峡谷 丘陵 平原 "
    "草原 沙漠 森林 树林 竹林 芦苇荡 江河 小溪 池塘 水库 "
    "海岸 沙滩 礁石 灯塔 渔船 花朵 草叶 松针 银杏 梧桐 "
    "柳树 杨树 桂花 荷花 梅花 猫 狗 鸟 鱼 蝴蝶 "
    "蜜蜂 蜻蜓 麻雀 乌鸦 白鸽 画卷 照片 海报 素描 油画 "
    "书法 印章 乐谱 唱片 乐器 钢琴 吉他 小提琴 鼓 笛子 "
    "二胡 古筝 哨子 铃铛 钟声 书籍 杂志 刊物 专栏 标题 "
    "段落 句子 词语 标点 注释 电脑 手机 平板 显示器 鼠标 "
    "打印机 路由器 摄像头 耳机 麦克风 程序 算法 网页 数据库 服务器 "
    "网络 病毒 密码 账号 备份 公司 部门 会议 报告 合同 "
    "发票 预算 工资 奖金 客户 市场 摊位 货架 柜台 招牌 "
    "广告 促销 折扣 价签 行李 包裹 箱子 篮子 瓶子 罐子 "
    "盒子 袋子 纸盒 木头 钢铁 陶瓷 塑料 布料 皮革 纸张 "
    "橡胶 大理石 圆形 方形 三角形 直线 曲线 弧线 阴影 轮廓 "
    "色彩 纹理 上午 正午 傍晚 夜里 凌晨 假日 节庆 传说 "
    "寓言 神话 谜语 笑话 游戏 棋局 牌局 赌注 病历 药方 "
    "药片 胶囊 针剂 体温 血压 脉搏 伤口 绷带 "
    "餐馆 食堂 小馆 菜单 菜谱 食材 面团 酥皮 糕点 "
    "饼干 浓汤 高汤 酱汁 陈醋 食用油 黄油 奶酪 酸奶 "
    "咖喱 肉桂 香草 生姜 大蒜 洋葱 胡萝卜 土豆 番茄 "
    "黄瓜 白菜 菠菜 蘑菇 南瓜 杏仁 花生 核桃 芝麻 "
    "豆腐 煎蛋 松饼 麦片 布丁 糖果 巧克力 焦糖 果酱 "
    "薄荷 柠檬水 浓缩咖啡 拿铁 奶昔 汽水 保温壶 水壶 筷子 "
    "吸管 餐巾 围裙 老鹰 隼 燕子 企鹅 鹈鹕 鹭 "
    "孔雀 鹦鹉 金丝雀 知更鸟 蜥蜴 乌龟 蛇 青蛙 蟾蜍 "
    "鳄鱼 鲨鱼 章鱼 鱿鱼 螃蟹 龙虾 虾 珊瑚 水母 "
    "刺猬 兔子 鹿 驼鹿 野牛 骆驼 驴 骡 山羊 "
    "绵羊 羊羔 小猪 牛犊 小马 小猫 小狗 蚂蚁 甲虫 "
    "蟋蟀 蚱蜢 瓢虫 蜗牛 扫描仪 调制解调器 防火墙 集群 数据集 "
    "参数 张量 词元 提示词 延迟 吞吐量 缓存 缓冲区 快照 "
    "基准 代码库 仓库 提交 分支 部署 回滚 补丁 二进制 "
    "编译器 运行时 框架 模块 插件 视口 带宽 建筑师 水管工 "
    "电工 木匠 泥瓦匠 焊工 裁缝 园丁 农民 渔夫 猎人 "
    "矿工 水手 飞行员 列车员 机械师 技术员 分析师 策展人 图书管理员 "
    "档案员 会计 审计员 经纪人 收银员 快递员 服务员 引座员 旁白 "
    "学徒 实习生 志愿者 裁判 教练 队长 队友 对手 观众 "
    "卫星 望远镜 显微镜 雷达 声呐 罗盘 温度计 气压计 陀螺仪 "
    "磁铁 棱镜 透镜 激光 晶体管 电容 电阻 半导体 晶体 "
    "合金 聚合物 混凝土 沥青 灰泥 胶合板 玻璃纤维 树脂 珐琅 "
    "清漆 颜料 染料 帆布 羊皮纸 挂毯 马赛克 壁画 版画 "
    "蚀刻 半身像 基座 画架 调色板 跑道 机库 候车厅 闸机 "
    "自动扶梯 货运 机车 车厢 有轨电车 地铁 高架桥 人行横道 环岛 "
    "路口 路缘石 排水沟 井盖 路灯柱 广告牌 售货亭 货摊 船坞 "
    "筒仓 铸造厂 磨坊 精炼厂 车间 画室 和声 节奏 韵律 "
    "副歌 诗句 民谣 赞歌 摇篮曲 交响曲 协奏曲 奏鸣曲 前奏曲 "
    "间奏曲 渐强 揉弦 手风琴 班卓琴 曼陀林 尤克里里 口琴 单簧管 "
    "萨克斯 双簧管 大管 大号 定音鼓 铜钹 木琴 合成器 采样器 "
    "放大器 调音台 墨水笔 羽毛笔 打字机 速记 誊本 备忘录 公告 "
    "清单 凭单 条约 宪章 法令 条款 修正案 选票 公投 "
    "人口普查 登记册 词汇表 附录 参考文献 "
)

ZH_VERBS = words(
    "摇晃 亮起 熄灭 落下 升起 散开 聚拢 掠过 停留 退去 "
    "涌来 闪烁 沉入 浮起 蔓延 断裂 合拢 盘旋 停驻 流淌 "
    "凝结 融化 燃烧 冷却 回响 低垂 绽开 滑落 穿过 越过 "
    "停在 望向 亮着 暗下去 慢下来 静下来 推开 掩上 敲响 叩击 "
    "擦亮 抹去 折叠 摊开 系紧 松开 漫步 徘徊 疾走 奔向 "
    "折返 拐过 攀上 滑下 跌坐 站稳 倾听 凝视 瞥见 端详 "
    "搜寻 摸索 拾起 放下 递给 接过 低声 轻声 呼喊 应和 "
    "争辩 解释 沉默 犹豫 揣测 确信 生长 抽芽 舒展 卷曲 "
    "枯萎 飘落 旋转 翻涌 浸润 蒸发 加热 煮沸 降温 烘干 "
    "洗净 晾晒 装满 倒空 溢出 记录 描摹 勾勒 排版 校对 "
    "归档 封存 拆开 续写 涂改 装订 印刷 复印 扫描 拍摄 "
    "冲洗 剪辑 播放 暂停 回放 登录 退出 上传 下载 同步 "
    "备份 刷新 重启 更新 删除 编织 缝补 裁剪 熨烫 晾干 "
    "刷洗 打磨 上漆 镶嵌 雕刻 购买 出售 租借 归还 兑换 "
    "支付 结算 赊账 讨价 还价 邀请 拜访 送别 迎接 陪同 "
    "引路 带路 排队 插队 让座 同意 拒绝 赞成 反对 承认 "
    "否认 宣布 透露 隐瞒 泄露 安慰 鼓励 提醒 警告 劝说 "
    "责备 夸奖 埋怨 抱怨 道谢 思考 琢磨 推敲 设想 计划 "
    "安排 筹备 组织 协调 落实 等待 守候 错过 追赶 挽留 "
    "告别 重逢 相认 送行 呼吸 叹息 咳嗽 打喷嚏 打哈欠 颤抖 "
    "出汗 脸红 微笑 皱眉 抬头 低头 转身 侧身 弯腰 蹲下 "
    "跪坐 站立 躺下 翻滚 开门 关门 上锁 解锁 拉闸 通电 "
    "断电 点火 熄火 扬帆 起锚 靠岸 登机 降落 发车 到站 "
    "换乘 绕行 直行 拐弯 起风 下雨 下雪 打雷 结冰 起雾 "
    "放晴 转凉 回暖 开花 结果 落叶 发芽 生根 攀爬 缠绕 "
    "收拢 "
    "闲逛 大步走 踮脚 跋涉 拖步 慢跑 冲刺 蹦跳 跨越 "
    "俯冲 闪身 躲闪 滑行 滑移 翻转 收集 汇总 拼装 "
    "驱散 分发 归类 标注 打包 拆封 封口 扣紧 钩住 "
    "闩上 焊接 粘合 粘贴 夹紧 钉住 拧紧 抿 小口喝 "
    "细嚼 咬碎 吞咽 品尝 撒料 揉面 搅打 搅动 煨 "
    "烘烤 炙烤 油煎 清蒸 腌制 点缀 切片 切丁 削皮 "
    "磨碎 捣碎 过滤 核查 校验 验证 加密 解密 编码 "
    "解析 编译 绘制 量化 校准 优化 限流 批处理 流式传输 "
    "缓冲 清空 低语 嘟囔 结巴 惊呼 宣告 背诵 复述 "
    "缩写 拼写 加标点 配字幕 转录 翻译 口译 打趣 奉承 "
    "道歉 原谅 祝贺 哀悼 欢呼 喝倒彩 鼓掌 起哄 点燃 "
    "捂灭 微光 泛光 刺眼 模糊 变清晰 聚焦 变暗 泛红 "
    "发白 发明 发现 探索 勘测 抽样 测量 估算 推断 "
    "演绎 证明 证伪 佐证 反驳 撤退 投降 后撤 入侵 "
    "防守 进攻 掩护 伏击 俘获 释放 营救 护送 点动 "
    "下沉 弹起 摇摆 抖动 颤动 抽搐 畏缩 后仰 伸展 "
    "蜷曲 攥紧 安装 卸载 配置 链接 挂载 格式化 分区 "
    "克隆 分叉 合并 变基 "
)

ZH_ADJS = words(
    "安静 潮湿 清冷 昏黄 破旧 陌生 陈旧 苍白 深蓝 灰白 "
    "明亮 黯淡 狭窄 空旷 温暖 冰凉 缓慢 匆忙 细碎 破碎 "
    "完整 遥远 空荡 拥挤 干净 凌乱 模糊 清晰 寂静 沉默 "
    "褪色 起雾 泛旧 发白 银灰 墨绿 赭红 金黄 靛蓝 米白 "
    "漆黑 透亮 晦暗 斑驳 柔软 坚硬 粗糙 光滑 轻薄 厚重 "
    "锋利 圆润 笔直 弯曲 温热 凛冽 闷热 干爽 阴沉 晴朗 "
    "微凉 湿热 寒冷 炽烈 悠闲 焦灼 忐忑 笃定 孤寂 欢欣 "
    "疲惫 从容 诧异 怅然 崭新 精良 简陋 华美 素净 别致 "
    "妥帖 突兀 隐秘 显眼 湍急 平缓 深邃 浅显 辽阔 逼仄 "
    "高耸 低矮 绵长 短暂 清脆 沉闷 刺耳 悠远 细微 洪亮 "
    "沙哑 轻柔 急促 绵密 宽阔 纤细 粗壮 瘦削 丰盈 娇小 "
    "高大 平坦 陡峭 崎岖 湿润 干燥 油腻 清爽 黏稠 稀薄 "
    "浓稠 滚烫 冰镇 温润 香甜 苦涩 酸涩 辛辣 咸鲜 清淡 "
    "醇厚 甘甜 乏味 鲜美 芬芳 刺鼻 呛人 腐坏 发霉 焦糊 "
    "清香 褐红 浅紫 鹅黄 天青 藏青 灰褐 象牙 乌黑 雪白 "
    "绯红 古旧 摩登 复古 简约 繁复 华丽 朴实 精巧 笨重 "
    "轻盈 镇定 慌张 犹豫 果断 羞怯 大方 内向 开朗 固执 "
    "随和 慷慨 吝啬 谦逊 傲慢 真诚 虚伪 友善 冷漠 慈悲 "
    "严厉 忙碌 空闲 充实 空虚 热闹 冷清 繁杂 简明 琐碎 "
    "关键 可靠 可疑 稳妥 危险 安全 舒适 别扭 方便 麻烦 "
    "顺手 准时 迟到 提前 延后 紧凑 宽松 漫长 飞快 迟钝 "
    "敏捷 "
    "酥脆 爽脆 耐嚼 多汁 鲜嫩 松软 奶香 浓郁 酸爽 "
    "烟熏 焦香 糖渍 腌渍 蜜渍 挂霜 洒满阳光 月色朦胧 星光璀璨 "
    "薄雾弥漫 阴云密布 细雨绵绵 滂沱 微风吹拂 狂风阵阵 霜白 灼热 严寒 "
    "手工 量产 可回收 可降解 一次性 可补充 可复用 可水洗 可折叠 "
    "可调 模块化 哑光 亮面 半透 虹彩 荧光 磷光 珠光 "
    "金属感 丝绒 颗粒感 粉状 结晶 宽敞 通透 便携 流线 "
    "空气动力 人体工学 对称 不对称 锥形 锯齿 波纹 悦耳 不协和 "
    "有节奏 打击感 共鸣 回荡 放大 坦率 委婉 直白 诙谐 "
    "挖苦 恳切 庄重 顽皮 狡黠 闷闷不乐 暴躁 安详 可信 "
    "存疑 有争议 一致 临时 定论 详尽 粗略 未来感 怀旧 "
    "当代 前卫 主流 小众 无处不在 稀缺 丰沛 坚韧 易碎 "
    "易变 稳定 反复无常 偶发 间歇 同步 依次 室内 户外 "
    "城郊 大都会 外省 国际化 游牧 久坐 无标记 未署名 匿名 "
    "化名 加密 压缩 归档 废弃 过时 "
)

ZH_ADVS = words(
    "缓慢地 静静地 悄悄地 忽然 轻轻地 依然 仍旧 已经 再次 渐渐 "
    "缓缓 默默 偶尔 始终 一直 仿佛 似乎 慢慢 悄悄 反复 "
    "陡然 骤然 蓦地 猛地 倏地 微微 稍稍 略微 几乎 简直 "
    "索性 干脆 特意 恰好 正巧 径直 径自 单独 悄然 匆忙地 "
    "从容地 仔细地 认真地 接连 陆续 交替 不断 屡次 一度 曾经 "
    "尚未 即将 马上 转眼间 顷刻间 一时间 不远处 半空中 渐渐地 慢慢地 "
    "偷偷地 暗暗地 冷冷地 淡淡地 猛然 忽而 旋即 随即 立刻 立即 "
    "顿时 霎时 顷刻 刹那 间或 时常 往往 通常 大体 大致 "
    "差不多 完全 格外 分外 尤其 特别 相当 十分 非常 极其 "
    "有点 大概 也许 或许 恐怕 想必 未必 难道 究竟 到底 "
    "不约而同 不紧不慢 若无其事 若有所思 小心翼翼 漫不经心 迫不及待 不假思索 一如既往 出乎意料 "
    "潜移默化 接二连三 "
    "心不在焉 漫无目的 不安 抱歉地 忧虑地 热切 笨拙 腼腆 幸福地 "
    "气喘吁吁 轻快 随意 谨慎 愉快 笨手笨脚 始终如一 令人信服 有礼 "
    "羞怯 果断 刻意 小心 拼命 勤勉 昏昏欲睡 认真 毫不费力 "
    "优雅 强调地 无止境 精力充沛 热情 显然 明确 微弱 狂热 "
    "凶猛 深情 慌乱 慷慨 感激 习惯性 匆忙 由衷 无奈 "
    "诚实 满怀希望 不耐烦 冲动 顺便 愤然 坚持 本能 专注 "
    "不由自主 欢欣 懒散 悠闲 忠诚 机械 有条不紊 温和 哀伤 "
    "神秘 自然 紧张 顺从 执着 古怪 乐观 被动 沉思 "
    "顽皮 礼貌 缓慢 可预见 随机 轻率 欣然 懊悔 勉强 "
    "恭敬 焦躁 有节奏 僵硬 懊丧 讽刺 安然 熟练 困倦 "
    "迟缓 得意 节制 自发 平稳 严厉 固执 微妙 闷闷 "
    "猜疑 迅速 同情 委婉 温柔 不知疲倦 颤抖 得意洋洋 忐忑 "
    "一致 急切 含糊 奋力 警惕 疲惫 全心全意 怅然 苦笑 "
)

ZH_QUANTS = words(
    "一片 一盏 一场 一道 一串 一层 一丝 一阵 一束 一角 "
    "一段 一排 一行 一缕 一抹 一扇 一页 一枚 一艘 一列 "
    "一栋 一截 一汪 一簇 一杯 一碗 一壶 一盘 一勺 一把 "
    "一张 一条 一只 一双 一副 一套 一间 一座 一管 一盒 "
    "一箱 一包 一袋 一捆 一叠 一卷 一滴 一粒 一颗 一瞬 "
    "一晃 一度 一番 一程 一遭 一季 一宵 "
    "一弯 一泓 一捧 一掬 一竿 一杆 一台 一部 一帧 "
    "一阕 一帖 一剂 一茬 一陇 一垄 一垛 一丛 一树 "
    "一池 一柜 一屉 一炉 一锅 一笼 一席 一局 一回合 "
)

ZH_CONJS = words(
    "又 而 并且 却 随后 于是 然后 同时 或者 因为 "
    "所以 虽然 但是 接着 因而 以及 不仅 而且 既 也 "
    "一边 一面 尽管 可是 然而 否则 倘若 若是 只要 只有 "
    "除非 直到 "
    "况且 何况 要么 不然 要不 再者 反而 甚而 进而 "
    "从而 姑且 即便 "
)


PUNCT_ZH = "，。！？、；：…“”‘’（）【】"

PUNCT_EN = ",.!?;:()-'"


class TextMock(BaseMock[str]):
    """文本生成器。"""

    def generate(self, *, out: TextConfig | None = None) -> str:
        """按 chars / lang 生成模拟文本，首字符固定为中文或英文字母。"""
        cfg = out or self.cfg.text_config
        chars = cfg.chars
        lang = cfg.lang
        pieces: list[str] = []
        total = 0
        while total < chars:
            r = random.random()
            first = not pieces
            if lang == "en":
                if first or r < 0.86:
                    piece = self._en_phrase()
                elif r < 0.97:
                    if pieces and pieces[-1].endswith(" "):
                        trimmed = pieces[-1].rstrip()
                        total -= len(pieces[-1]) - len(trimmed)
                        pieces[-1] = trimmed
                    piece = f"{random.choice(PUNCT_EN)} "
                else:
                    piece = "\n"
            else:
                if first or r < 0.88:
                    piece = self._zh_phrase()
                elif r < 0.97:
                    piece = random.choice(PUNCT_ZH)
                else:
                    piece = "\n"
            pieces.append(piece)
            total += len(piece)
        return "".join(pieces)[:chars]

    @staticmethod
    def _en_phrase() -> str:
        """组合 2~9 词英文短语。"""
        r = random.random()
        if r < 0.12:
            return f"{random.choice(EN_DETS)} {random.choice(EN_ADJS)} {random.choice(EN_NOUNS)} "
        if r < 0.22:
            return f"{random.choice(EN_NOUNS)} {random.choice(EN_VERBS)} "
        if r < 0.33:
            return (
                f"{random.choice(EN_VERBS)} {random.choice(EN_PREPS)} "
                f"{random.choice(EN_DETS)} {random.choice(EN_NOUNS)} "
            )
        if r < 0.42:
            return f"{random.choice(EN_ADVS)} {random.choice(EN_VERBS)} "
        if r < 0.50:
            return f"{random.choice(EN_ADVS)} {random.choice(EN_ADJS)} {random.choice(EN_NOUNS)} "
        if r < 0.58:
            return (
                f"{random.choice(EN_DETS)} {random.choice(EN_ADJS)} {random.choice(EN_NOUNS)} "
                f"{random.choice(EN_VERBS)} "
            )
        if r < 0.65:
            return f"{random.choice(EN_NOUNS)} {random.choice(EN_CONJS)} {random.choice(EN_NOUNS)} "
        if r < 0.72:
            return (
                f"{random.choice(EN_ADJS)} {random.choice(EN_NOUNS)} {random.choice(EN_PREPS)} "
                f"{random.choice(EN_DETS)} {random.choice(EN_NOUNS)} "
            )
        if r < 0.80:
            return (
                f"{random.choice(EN_ADVS)} {random.choice(EN_VERBS)} {random.choice(EN_PREPS)} "
                f"{random.choice(EN_DETS)} {random.choice(EN_NOUNS)} "
            )
        if r < 0.87:
            return (
                f"{random.choice(EN_DETS)} {random.choice(EN_NOUNS)} "
                f"{random.choice(EN_VERBS)} {random.choice(EN_ADVS)} "
            )
        if r < 0.93:
            return (
                f"{random.choice(EN_ADJS)} {random.choice(EN_NOUNS)} {random.choice(EN_CONJS)} "
                f"{random.choice(EN_ADJS)} {random.choice(EN_NOUNS)} "
            )
        return (
            f"{random.choice(EN_DETS)} {random.choice(EN_ADJS)} {random.choice(EN_NOUNS)} "
            f"{random.choice(EN_PREPS)} {random.choice(EN_DETS)} {random.choice(EN_ADJS)} {random.choice(EN_NOUNS)} "
        )

    @staticmethod
    def _zh_phrase() -> str:
        """组合 3~20 字中文短语。"""
        r = random.random()
        if r < 0.10:
            return f"{random.choice(ZH_QUANTS)}{random.choice(ZH_ADJS)}的{random.choice(ZH_NOUNS)}"
        if r < 0.20:
            return f"{random.choice(ZH_ADJS)}的{random.choice(ZH_NOUNS)}"
        if r < 0.30:
            return f"{random.choice(ZH_NOUNS)}{random.choice(ZH_VERBS)}"
        if r < 0.39:
            return f"{random.choice(ZH_ADVS)}{random.choice(ZH_VERBS)}"
        if r < 0.48:
            return f"{random.choice(ZH_NOUNS)}{random.choice(ZH_ADVS)}{random.choice(ZH_VERBS)}"
        if r < 0.56:
            return f"{random.choice(ZH_ADJS)}的{random.choice(ZH_NOUNS)}{random.choice(ZH_VERBS)}"
        if r < 0.64:
            return (
                f"{random.choice(ZH_NOUNS)}{random.choice(ZH_VERBS)}{random.choice(ZH_CONJS)}{random.choice(ZH_VERBS)}"
            )
        if r < 0.72:
            return (
                f"{random.choice(ZH_QUANTS)}{random.choice(ZH_NOUNS)}{random.choice(ZH_ADVS)}{random.choice(ZH_VERBS)}"
            )
        if r < 0.80:
            return f"{random.choice(ZH_ADVS)}{random.choice(ZH_ADJS)}的{random.choice(ZH_NOUNS)}"
        if r < 0.87:
            return (
                f"{random.choice(ZH_ADJS)}的{random.choice(ZH_NOUNS)}"
                f"{random.choice(ZH_CONJS)}{random.choice(ZH_ADJS)}的{random.choice(ZH_NOUNS)}"
            )
        if r < 0.94:
            return f"{random.choice(ZH_NOUNS)}的{random.choice(ZH_NOUNS)}{random.choice(ZH_VERBS)}"
        return (
            f"{random.choice(ZH_QUANTS)}{random.choice(ZH_ADJS)}的{random.choice(ZH_NOUNS)}"
            f"{random.choice(ZH_ADVS)}{random.choice(ZH_VERBS)}"
        )

    def sse_chunks(self, text: str, model: str, chunk_id: str, *, chunk_size: int | None = None) -> list[str]:
        """OpenAI 流式分片序列。"""
        size = chunk_size or self.cfg.text_config.sse_chunk_size
        chunks = [self._chunk(chunk_id, model, text[i : i + size]) for i in range(0, len(text), size)]
        chunks.append(self._chunk(chunk_id, model, None, finish=True))
        chunks.append("data: [DONE]\n\n")
        return chunks

    @staticmethod
    def _chunk(chunk_id: str, model: str, content: str | None, finish: bool = False) -> str:
        delta = {"content": content} if content is not None else {}
        chunk = {
            "id": chunk_id,
            "object": "chat.completion.chunk",
            "created": int(time.time()),
            "model": model,
            "choices": [{"index": 0, "delta": delta, "logprobs": None, "finish_reason": "stop" if finish else None}],
        }
        return f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n"

    def anthropic_sse_chunks(
        self, text: str, model: str, msg_id: str, *, input_tokens: int, chunk_size: int | None = None
    ) -> list[str]:
        """Anthropic SSE 事件序列。"""
        size = chunk_size or self.cfg.text_config.sse_chunk_size
        message = {
            "id": msg_id,
            "type": "message",
            "role": "assistant",
            "content": [],
            "model": model,
            "stop_reason": None,
            "stop_sequence": None,
            "usage": {"input_tokens": input_tokens, "output_tokens": 0},
        }
        events: list[tuple[str, dict]] = [
            ("message_start", {"message": message}),
            ("content_block_start", {"index": 0, "content_block": {"type": "text", "text": ""}}),
            *(
                ("content_block_delta", {"index": 0, "delta": {"type": "text_delta", "text": text[i : i + size]}})
                for i in range(0, len(text), size)
            ),
            ("content_block_stop", {"index": 0}),
            (
                "message_delta",
                {
                    "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                    "usage": {"output_tokens": estimate_tokens(text)},
                },
            ),
            ("message_stop", {}),
        ]
        return [self._anthropic_event(event_type, data) for event_type, data in events]

    @staticmethod
    def _anthropic_event(event_type: str, data: dict) -> str:
        payload = {"type": event_type, **data}
        return f"event: {event_type}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


def create_router(cfg: Settings) -> APIRouter:
    """构建文本路由。"""
    router = APIRouter(prefix="/v1", tags=["text"])
    mock = TextMock(cfg)

    @router.post("/chat/completions", response_model=None)
    async def chat_completions(request: Request) -> Response:
        data = await read_body(request)
        mock_resp, error = mock.mock_response(data)
        if error is not None:
            return error
        model = str(data.get("model") or "mock-text")
        out = merge_output(cfg.text_config, data)
        text = mock_text(mock_resp) if mock_resp and mock_resp.has_content else mock.generate(out=out)
        chunk_id = f"chatcmpl-{uuid7().hex}"
        in_tokens = prompt_tokens(data)
        out_tokens = estimate_tokens(text)
        headers = mock.mock_headers(mock_resp)
        status = mock.mock_status(mock_resp)
        if data.get("stream"):
            return sse_response(
                mock.sse_chunks(text, model, chunk_id, chunk_size=out.sse_chunk_size),
                headers=headers,
                status_code=status,
            )
        return JSONResponse(
            content={
                "id": chunk_id,
                "object": "chat.completion",
                "created": int(time.time()),
                "model": model,
                "choices": [{"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}],
                "usage": {
                    "prompt_tokens": in_tokens,
                    "completion_tokens": out_tokens,
                    "total_tokens": in_tokens + out_tokens,
                },
            },
            headers=headers,
            status_code=status,
        )

    @router.post("/messages", response_model=None)
    async def messages(request: Request) -> Response:
        data = await read_body(request)
        mock_resp, error = mock.mock_response(data, style="anthropic")
        if error is not None:
            return error
        model = str(data.get("model") or "mock-text")
        out = merge_output(cfg.text_config, data)
        text = mock_text(mock_resp) if mock_resp and mock_resp.has_content else mock.generate(out=out)
        msg_id = f"msg_{uuid7().hex}"
        in_tokens = prompt_tokens(data)
        out_tokens = estimate_tokens(text)
        headers = mock.mock_headers(mock_resp)
        status = mock.mock_status(mock_resp)
        if data.get("stream"):
            return sse_response(
                mock.anthropic_sse_chunks(text, model, msg_id, input_tokens=in_tokens, chunk_size=out.sse_chunk_size),
                headers=headers,
                status_code=status,
            )
        return JSONResponse(
            content={
                "id": msg_id,
                "type": "message",
                "role": "assistant",
                "content": [{"type": "text", "text": text}],
                "model": model,
                "stop_reason": "end_turn",
                "stop_sequence": None,
                "usage": {"input_tokens": in_tokens, "output_tokens": out_tokens},
            },
            headers=headers,
            status_code=status,
        )

    return router
