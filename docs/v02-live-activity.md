# 一個体・活動世界と配信チャネル (#1204)

RelayのSelfは一つ。Minecraft・VTuber（トーク専用の身体）・将来のRoblox等は
明示的に選択する活動世界/身体であり、主世界の固定指定はない。世界切替は
現行の停止・保存・原Bodyの所有権解放・新セッション/身体観測を経る。
複数の物理Bodyを書き換える同時フルダイブは、この候補の対象外。

一方で配信は活動中のSelfが外部と交流・表現するチャネルである。ゲーム操作を
継続しながらコメントを知覚し、Talk Topic × AudienceのGoalを通常のL1に
提示できる。スタジオの単独トークは従来どおり。別のSelf、LLM、Memory、
Soul、Will、Continuity、会話用スケジューラを追加しない。

## 接続契約

* 既存Studioに明示的な activity_world がある時だけ、通常のWorld Bodyと
  Studioの発話口を同一Runtime/個体/Selfセッションに接続する。身体の
  Native観測sequenceと世界/身体epoch、配信のroute/generation/sequenceを
  区別する。死亡/リスポーンで配信の視聴者や関係性をリセットしない。
* 操作/STOP/WALは元Bodyの所有権を尊重する。CHATはStudioが担う。
  独立チャネルの観測はゲームの効果証拠や資源状態を書き換えない。
* L1とL2は一つの認知枠を共有する。通常の物理Skillと発話は、
  実行資源が独立していれば並行できる。実行中のMOVE等は思考待ちにしない。
  危険知覚/反射は既存の高速経路で優先し、保留中のTALKを中断。
  実際の危険が去れば新しい通常選択機会が生じる。中断前の古い
  発話許可を無条件に再生するのではなく、現在有効な話題で判断する。
* Recentの生コメントを物理L1のRecentへ再注入しない。L2はE16以前からの
  話者・Audience・引用・関係性・知識と経験・許可された検索結果を保持する。
  live_activity=true の明示された公開契約でのみ、現在の身体の有無、
  実際に同一フレームで観測した安全な集約メーターと進行中の操作名を
  TALKに投影する。座標、内部対象ID、秘密の意図、未確認成功は渡さない。
  この投影は学習された知識でも、過去経験の証拠でもない。
* 既存の認証、出力境界、単一LLM枠、Cache profile、STOPと保存は維持。
  公開コメントプラットフォーム、新しい音声/Avatar/ASR/VLM、Roblox、
  自動実況トリガー、公開放送、本番接続を追加しない。

## 起動設定（既存Selfの隔離CPU確認用例。通常は未指定）

既存のSelfで別途設定したStudio用認証と正確なSoul version/grantを使う。

    directory = "self"
    world = "studio_private"
    activity_world = "mock_survival"
    backend = "mock"
    backup_daily = false

    [studio_private]
    world_id = "outdoor"
    self_id = "<existing self id>"
    soul_version = "<existing soul version>"
    automatic_talk = true
    relationships = true
    live_activity = true

通常の studio コマンドに --arm-private-aituber と --local-console-http が必要。
activity_world を省略すると従来のStudio単独となる。
Minecraft DEVを選択する場合は activity_world = "minecraft_dev" と従来の
[minecraft_dev]、計測済みllama_cpp設定、既に初期化されたSelf/WALを使用し、
追加で --arm-isolated-dev を明示する。Minecraft観測専用の
activity_world = "minecraft_observe" にも従来の制約が適用される。
新しいポート公開・追加Native権限・自動起動を伴わない。
既存の検証済みSWA修正プロファイルだけでCache ONを選択可能とし、旧版はOFF。

## 検証範囲

tests/test_v02_outdoor_studio.py は本物のRuntime/Compiler/Memory/Studio
経路を使う決定論的CPU fixtureである。物理BodyとLLM出力は模擬。
同じL1に身体/会話候補がある、MOVE中に会話しL2中にMOVEが終了する、
単一LLM枠、危険時中断と安全後再判断、死亡/復帰、二視聴者の区別、
権限のない身体情報の遮断、同時STOP、認証済みCLI/ASGI経路、
観測sequenceの独立を確認する。
実際のMinecraft/Gemma生成、可聴音声の割込み、OBS配信、動的な世界切替は
このCPU fixtureで新たに認定していない。従来の逐次世界切替の回帰を併用する。
