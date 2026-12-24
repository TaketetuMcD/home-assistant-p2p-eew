# P2P EEW の音源

Home Assistant の **メディア → P2P EEW** で1音ずつ試聴できます。再生先と音量を確認し、周囲の人に知らせてから再生してください。試聴だけでは地震のイベントは発生しません。

| 音 | 内容 | 長さ | ファイル |
|---|---|---:|---|
| 閃光 | 低音と金属的な高音が重なる三音を2回。初回警報の標準音 | 4.64秒 | [warning.wav](custom_components/p2p_eew/sounds/warning.wav) |
| 上昇 | 駆け上がるチャイムを3回。予測震度上昇の標準音 | 4.50秒 | [update.wav](custom_components/p2p_eew/sounds/update.wav) |
| ビーコン | 音の高さが変わる電子パルスを2回 | 4.20秒 | [beacon.wav](custom_components/p2p_eew/sounds/beacon.wav) |
| 琴波 | 琴を思わせる弦の連続音と余韻 | 3.72秒 | [koto.wav](custom_components/p2p_eew/sounds/koto.wav) |
| 水晶 | ガラスの澄んだ響きとゆっくり消える余韻 | 3.72秒 | [glass.wav](custom_components/p2p_eew/sounds/glass.wav) |
| ウェストミンスターの鐘 | 学校のチャイムでおなじみの旋律から8音 | 5.37秒 | [westminster.wav](custom_components/p2p_eew/sounds/westminster.wav) |
| ベートーヴェン「運命」 | 交響曲第5番の冒頭を金管風に再現 | 3.86秒 | [fifth.wav](custom_components/p2p_eew/sounds/fifth.wav) |
| テスト | 音量を抑えたやわらかな三音。テスト専用 | 1.84秒 | [test.wav](custom_components/p2p_eew/sounds/test.wav) |

実警報には、日常の時報・着信・玄関チャイムなどと区別しやすい音を選び、同居する人にも意味を共有してください。これらの音は公式の緊急地震速報の報知音とは異なります。

## 制作・権利について

- **オリジナル6音**（閃光、上昇、ビーコン、琴波、水晶、テスト）は、OpenAI Soundでこの統合向けに生成し、冒頭の余白、繰り返し、音量、余韻を編集しました。外部の録音やサンプルは使用していません。生成物の扱いについては[OpenAIの利用規約](https://openai.com/policies/terms-of-use/)を参照してください。
- **ウェストミンスターの鐘**は、1793年の Cambridge Quarters の半時の奏法（第2・第3フレーズ）を使用しています。[ケンブリッジの Great St Mary's 教会](https://www.greatstmarys.org/bells)が由来を紹介しています。
- **「運命」**は、ベートーヴェンの交響曲第5番ハ短調 作品67（1808年初演）第1楽章の冒頭2フレーズです。[作品解説](https://www.britannica.com/topic/Symphony-No-5-in-C-Minor-Op-67)と[作曲者の生没年](https://www.britannica.com/biography/Ludwig-van-Beethoven)を参照してください。

上記2曲の原曲は日本で著作権の保護期間が満了しています。[文化庁の保護期間に関するQ&A](https://www.bunka.go.jp/seisaku/chosakuken/hokaisei/kantaiheiyo_chosakuken/1411890.html)を参照してください。いずれも古い原曲の旋律をもとに、[Pythonの生成スクリプト](tools/render_public_domain.py)で作った独自の音源です。現代の編曲譜、時計塔や学校での録音、市販音源、放送局や携帯電話の緊急地震速報音は使用していません。

同梱のWAVには、このプロジェクトの[MITライセンス](LICENSE)を適用します。保護期間の満了した原曲自体の利用を制限するものではありません。独自に指定する音源については利用・再配布条件を別途確認してください。

## 技術情報

すべて44.1 kHz、16ビット、モノラルのリニアPCM WAVです。主な警告音は約−16 LUFS、水晶は約−18 LUFS、テスト専用音は約−22 LUFSに調整しています。実際の聞こえ方はスピーカーと設置環境で変わります。

独自のオートメーションでは `media-source://p2p_eew/ファイル名` を使います。たとえば琴波は次のように指定します。

```yaml
action: media_player.play_media
target:
  entity_id: media_player.living_room
data:
  media_content_id: media-source://p2p_eew/koto.wav
  media_content_type: audio/wav
```

`python3 tools/render_public_domain.py` で名曲2音のみを再生成できます。統合の実行時に音声合成、外部の音源取得、生成AIへの接続は行いません。
