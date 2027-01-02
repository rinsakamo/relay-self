# v0.2: Minecraft と private Studio を同じ Self で使う

この統合では、新しい Self や認知ループは増やさない。既存 Runtime の
World Body を切り替える。切替は片方を STOP → 最終 Save → もう片方を起動する流れ。
1 個体の同時起動や、実行中の接続差し替えは対象外で、従来の個体ロックを使う。

- 両設定の `directory` は**同じ Self の実ディレクトリ**を指す（相対パスは設定ファイル基準）。
  既存の Self で `create` を再実行しない。
- Minecraft 側は既存の Minecraft 設定、AITuber 側は既存の private Studio を使う。
  Studio には同じ Self ID / Soul バージョンと、必要な開示参照だけを明示する。
  アバター・音声・ブラウザの接続方法および LAN 承認手順は既存のものと同じ。
- Soul、Will、Understanding、Memory、Continuity は同じ保存先に残る。
  現在の身体状態・行動権限は新しい World Body の観測で取り直す。
  ゲーム内の実経験は開示許可された記録だけを過去として語れる。教示知識は実体験にしない。
  Studio の視聴者情報や会話要約を他の起動セッションの通常 L1 Recent に流さない。
  物理行動の過去の結果は既存のルールで利用できる。
- `llama_cpp.engine_build` が正規設定キー。旧 Studio の `expected_build` は同じ項目の
  別名として取り込む。混在指定は拒否する。既定は b11066 / cache OFF。
  ON は指定の v1.3.0＋SWA 修正版・1 スロット・対応モデル／テンプレート・
  測定プロファイルで明示的に有効化する。SWA では同じ Soul 前置きで既存の
  SELECT、QUESTION、TALK 等に渡す。会話の権限・根拠の順序は TALK 専用のまま。
  新しいプロファイル識別子で ON/OFF の較正を分離する。キャッシュ速度と生成品質は
  実モデルで比較するまで未確認。
