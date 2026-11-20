# LLM agent memory：來源追溯與自我輸出污染

狀態：draft · 查證日 2026-11-20 · 讀的是各專案當日 HEAD

- Letta `/letta-ai/letta` `archive` 分支 `56ba9c2`（2026-08-14）；現行產品文件 `docs.letta.com`
- Mem0 `mem0ai/mem0` `main` `fff8a64`（2026-11-18）
- Graphiti `getzep/graphiti` `main` `9b8a463`（2026-11-20）；Zep 文件 v4
- LangMem `langchain-ai/langmem` `main` `4beb9c3`（2026-11-16）；LangGraph 文件
- OpenAI ChatGPT Memory 說明頁（頁面標示 Updated: 1 hour ago）

## 0. 為什麼問這個（本地基線）

`mind` 已經要求記憶帶來源與取代關係：

- `write_memory(*, kind, body, reason, source_session, tags, supersedes=None)`，缺 `reason` 或非自省的 `source_session` 直接拒絕（`docs/architecture/modules/memory.md:49-64`）。
- `source_session` 欄位，agent 自省時為 null（`docs/architecture/data-model.md:97`）。
- `supersedes` 存在時舊記錄標 `superseded_by`，不刪除（`memory.md:63`）。

所以要查的是三件本地規格還沒回答的事：來源要不要細到 **turn / message**、要不要存 **證據原文**、要不要 **排除自己的輸出**。

## 1. Letta（前 MemGPT）

現行 Letta Code 與 V1 API 是兩套記憶體制。V1（`archive` 分支）是核心記憶區塊＋archival passages＋recall messages 三層；現行是 MemFS（git 版控的記憶目錄）。

| # | 問題 | 觀察 | 來源 |
|---|---|---|---|
| 1 | 來源欄位 | **無 turn/message 級來源。** `Passage` 只有 `archive_id`、`file_id`、`file_name`（僅檔案來源）、`metadata`（自由 dict）、`tags`。`Block` 有 `label`、`value`、`description`、`metadata`，沒有來源。訊息 `Message` 才有 `step_id`、`run_id`、`conversation_id`、`otid`——那是對話訊息，不是記憶。 | `letta/schemas/passage.py`、`block.py`、`message.py`（archive 分支） |
| 2 | 存原文 | 兩層都存原文：passage 的 `text`、block 的 `value` 就是全文。但**事實與其出處沒有連結**，模型可以把「使用者說 X」寫成「使用者喜歡 Y」。 | 同上 |
| 3 | 進 prompt 的機制 | 三種並存：(a) 記憶根目錄的 Markdown 每回合**自動全量**進 system prompt（「Files at the memory root are loaded into the agent's system prompt on every turn」）；(b) 子目錄不在 context，agent 用檔案工具**自己讀**；(c) V1 的 `archival_memory_search`、`conversation_search` 是**模型發起的 tool call**。 | `docs.letta.com/concepts/memfs/index.md`；`letta/functions/function_sets/base.py` |
| 4 | 對話歷史與記憶分開 | 是。訊息在 messages 表，記憶在 MemFS／blocks。模型可查原始對話：`conversation_search`（支援 `query`、`roles`、`limit`、`start_date`、`end_date`），雲端另有 `letta messages search`。 | `base.py:conversation_search`；`memfs/index.md` |
| 5 | 新近／工作階段 | 目前 conversation 的近期訊息在 context；長期記憶跨 conversation 共用（「One agent can have many conversations, and every conversation uses the same agent identity and long-term memory」）。archival 檢索只有時間**過濾**（`start_datetime`/`end_datetime`），沒有文件記載的新近加權。壓縮摘要明文會丟來源：「A compaction summary can omit exact wording or provenance.」 | `docs.letta.com/concepts/conversations/index.md`；`base.py` |
| 6 | 矛盾／取代 | 現行靠 **git 版控**（「Every memory edit is committed to the MemFS git repository. This provides version history」）；V1 passage 有 `is_deleted` 軟刪；記憶區塊就地覆寫，schema 沒有「被誰取代」欄位，也沒有時間化的失效。 | `memfs/index.md`；`passage.py` |
| — | 自己的答案是否排除 | **沒有。** `conversation_search` 的 `roles` 預設 `None`，助理訊息一樣會被檢索；`roles=["user"]` 是可選過濾，不是預設。archival 記憶是 agent 自己寫的，沒有角色標記。Context Constitution 全文沒有 provenance、self-output、verification 這類原則。 | `base.py:conversation_search`；`context-constitution/constitution/CONSTITUTION.md` |

## 2. Mem0

| # | 問題 | 觀察 | 來源 |
|---|---|---|---|
| 1 | 來源欄位 | 有 **`attributed_to`**，值為 `"user"` / `"assistant"`——記「這句話是誰說的」，不是 session/turn id。抽取 prompt 定義：「Use "user" for facts stated by or about the user … Use "assistant" for information provided by the assistant (recommendations, confirmations, plans created, information researched)」。另有呼叫端自填 `metadata` dict，以及 `user_id`/`agent_id`/`run_id` 當 scope；沒有 turn id、沒有 URL 欄位。`attributed_to` 由 `get()`、`get_all()`、`search()` 回傳。 | `mem0/memory/main.py`（payload 寫入 `mem_metadata["attributed_to"]`）；`mem0/configs/prompts.py`；docs changelog 2026-06-24（PR #5629） |
| 2 | 存原文 | 預設 `infer=True` 只存抽取後事實（payload `data`），**原文不入庫**。`infer=False` 才把訊息原文直接寫成一條記憶。另有一張 `messages` 表存最近訊息，但那是抽取時的上下文，不是檢索來源。 | `main.py:add()` docstring；`mem0/memory/storage.py` |
| 3 | 進 prompt 的機制 | 套件本身**不注入**，由宿主呼叫 `search()`。官方 plugin 兩種都提供：`UserPromptSubmit` hook 做 query-driven prefetch（自動、依當下 prompt 取 top matches，可用 `MEM0_PREFETCH=false` 關），記憶工具則是模型發起。 | docs changelog 2026-06-30（mem0-plugin v0.2.12） |
| 4 | 對話歷史分開 | 有 `messages` 表（`session_scope`、`role`、`content`、`name`、`created_at`），但**沒有公開的原始對話檢索 API 或工具**。`GET /v1/memories/{id}/history` 是「記憶變更史」，不是對話。 | `storage.py`；docs `api-reference/memory/history-memory` |
| 5 | 新近／工作階段 | scope 靠 `user_id`/`agent_id`/`run_id` 過濾（`run_id` 即文件所稱的 episodic 邊界）。recency decay 是 Platform 功能，OSS 直接丟錯：「Project updates are not supported by the OSS Memory SDK.」 | `main.py`（`_OSSProject.update`、`get_decay_feature_error_message`） |
| 6 | 矛盾／取代 | 有 `history` 表：`memory_id`、`old_memory`、`new_memory`、`event`（ADD/UPDATE/DELETE）、`created_at`、`is_deleted`、`actor_id`、`role`。這是**變更史**，沒有事實有效期間。另有 `expiration_date`（過期後 search/get_all 隱藏）。 | `storage.py:_create_history_table`；`main.py` |
| — | 自己的答案是否排除 | **沒有，而且是刻意保留。** `AGENT_CONTEXT_SUFFIX` 要求把 agent 說的話記成「Agent recommended X」。反面證據：2026-07-14 changelog 記載 plugin 把 assistant 訊息標成 `role: "user"`，導致「I recommend we drop Redis」被存成使用者的偏好；修法是改成 `role: "assistant"`，**不是排除**。 | `prompts.py`；docs changelog 2026-07-14（mem0-plugin v0.2.13） |

## 3. Zep / Graphiti

Zep v4 是託管層，Graphiti 是開源核心；兩者 schema 對得上。

| # | 問題 | 觀察 | 來源 |
|---|---|---|---|
| 1 | 來源欄位 | **唯一做到逐訊息級的。** 事實存在 `EntityEdge`，欄位 `episodes: list[str]`（v4 文件寫 `episode_uuids`）= 來源 episode 的 UUID 清單；另有 `reference_time`、`valid_at`、`invalid_at`、`expired_at`、`created_at`。`EpisodicNode` 有 `source`（message/json/text/fact_triple）、`source_description`、`content`、`valid_at`、`episode_metadata`。**沒有 confidence 欄位**，且明文切割：「Source traceability records where information came from. It does not establish that the source content or a derived fact is true.」 | `graphiti_core/edges.py:EntityEdge`、`nodes.py:EpisodicNode`；`help.getzep.com/v4/source-traceability.md`、`/v4/facts.md` |
| 2 | 存原文 | 是。episode 原文永久保留：「Zep stores each episode verbatim alongside the entities, edges, and summaries it derives from that data」，可 `graph.episode.get` 取回。 | `/v4/episodes.md` |
| 3 | 進 prompt 的機制 | **自動、依相關性。** `thread.get_context()` 回傳 Context Block，以該 thread 最近 4 則訊息為 query 做 auto search（語意＋全文＋圖檢索），再跨整個 user graph 取。低階另有 `graph.search_edges`/`search_nodes`/`search_episodes`，文件另列「Agent tool」讓 agent 自己取。 | `/v4/retrieving-context.md`、`/v4/concepts.md` |
| 4 | 對話歷史分開 | 是。threads/messages 與 graph 分開；`GET /api/v4/threads/{uuid}/messages` 可讀原文，`graph.search_episodes` 可搜 episode。 | `/v4/sdk-reference/thread/list-messages.md`、`/v4/episodes.md` |
| 5 | 新近／工作階段 | 不是加權，是**時間語意**：`reference_time` 解析相對日期，`valid_at`/`invalid_at` 決定事實何時為真，Context Block 直接帶日期範圍（`FACT (Date range: from - to)`）。預設所有 thread 的訊息都進同一個 user graph。 | `/v4/facts.md`、`/v4/concepts.md` |
| 6 | 矛盾／取代 | **最完整。** 新資料會讓舊事實 `invalid_at`／`expired_at`，舊邊不刪除。文件例子：先「Kendra loves Adidas」後來改口，系統使舊事實失效並新增兩條。 | `/v4/facts.md` |
| — | 自己的答案是否排除 | **沒有。** 文件明說「add both the human and AI messages」；「all messages added to any thread of that user are ingested into that user's graph」。role 是 message 的欄位，但事實邊沒有「這是助理說的」旗標；只能自己用 `episode_metadata` 投影來做，不是內建行為。 | `/v4/adding-messages.md`、`/v4/concepts.md`、`/v4/source-traceability.md` |

## 4. LangMem / LangChain 長期記憶

| # | 問題 | 觀察 | 來源 |
|---|---|---|---|
| 1 | 來源欄位 | **無。** 記憶體 `Memory` 只有一個欄位 `content: str`；LangGraph store 的 `Item` 只有 `value`、`key`、`namespace`、`created_at`、`updated_at`。 | `src/langmem/knowledge/extraction.py:class Memory`；`docs.langchain.com/oss/python/langgraph/stores` |
| 2 | 存原文 | 只存抽取後文字。預設指示要求「Caveat uncertain or suppositional information with confidence levels (p(x))」「Quote supporting information when necessary」——**寫進 `content` 的散文，不是欄位**。 | `extraction.py:_MEMORY_INSTRUCTIONS` |
| 3 | 進 prompt 的機制 | **模型發起工具**：`create_search_memory_tool`、`create_manage_memory_tool` 掛在 `create_react_agent` 上。記憶形成分 hot path（對話中）與 background（事後 reflection）兩種，但檢索本身不是自動注入。 | `langmem/guides/memory_tools/`、`/concepts/conceptual_guide/` |
| 4 | 對話歷史分開 | 是。checkpointer 存 thread 級 state（`get_state`、`get_state_history`），BaseStore 存跨 thread 記憶；兩者由 LangGraph 明確分工。 | `docs.langchain.com/oss/python/langgraph/persistence` |
| 5 | 新近／工作階段 | 只到**提示詞層級**：預設指示說「strengthen based on reliability and recency」；概念文件說 relevance 應結合 similarity、importance 與 strength（「a function of how recently/frequently it was used」）。沒有實作層保證。 | `extraction.py`、`/concepts/conceptual_guide/` |
| 6 | 矛盾／取代 | 抽取器可發 Update／Remove 操作（`enable_updates`、`enable_deletes`），概念文件說系統要「deleting/invalidating or updating/consolidating」。但 store 是就地覆寫，只留 `updated_at`，沒有失效時間或歷史。 | `extraction.py`、`/concepts/conceptual_guide/` |
| — | 自己的答案是否排除 | **相反：明文要求保存自己的推理。** episodic memory 的指示是「Write the episode from the perspective of the agent within it … saving the agent's key internal thought process」，欄位含 `thoughts`、`action`。預設指示也要求學「about the user, itself, or how it should act」。 | `langmem/guides/extract_episodic_memories/`、`extraction.py:_MEMORY_INSTRUCTIONS` |

## 5. OpenAI ChatGPT 內建記憶

只有產品說明，**沒有 schema、沒有 API**（OpenAI API 沒有記憶體物件）。

| # | 問題 | 觀察 | 來源 |
|---|---|---|---|
| 1 | 來源欄位 | 使用者介面有 **Sources**：「Sources may appear below the response」，可指向 past chat、saved memory、custom instruction、file、connected email。但「Sources may not show every factor that shaped a response」，也沒有公開欄位名。 | Memory in ChatGPT 說明頁 |
| 2 | 存原文 | **未文件化。** 只說 saved memory「stored separately from chat history」。 | 同上 |
| 3 | 進 prompt 的機制 | **自動、依相關性**，不是模型工具：「Does ChatGPT search my history for every response? No. ChatGPT looks for relevant context when it is likely to improve a response.」 | 同上 |
| 4 | 對話歷史分開 | 是，兩個開關：`Reference saved memories` 與 `Reference chat history`；後者「use relevant information from past conversations」。 | 同上 |
| 5 | 新近／工作階段 | 只提到 saved-memory 控制項含「automatic prioritization」，沒有機制細節。另有 project-only memory 限制範圍。 | 同上 |
| 6 | 矛盾／取代 | 產品層有「version history」與「Don't mention this again」；後者「reduces future references … It does not delete the original source」。 | 同上 |
| — | 自己的答案是否排除 | **完全未文件化。** 說明頁對 assistant 訊息是否可成為記憶來源沒有任何敘述。 | 同上 |

## 6. 「自己的答案被回收」：專項查證

這是我搜得最深的一項。**五個系統沒有任何一個文件記載「排除自己的過去答案」或「把自己的答案標為未驗證」。** 以下是存在的外部機制：

| 來源 | 日期 | 機制 | 性質 |
|---|---|---|---|
| tensemem ADR 0007「Memory never learns from its own output」 | 2026-10-17 | 六條規則：把注入的記憶區塊用帶密鑰的 fence 包起來、抽取前移除 fenced span、**預設只從 user 撰寫的文字抽取**（assistant 訊息只當解讀上下文，不能當證據）、每筆操作必須附逐字 evidence quote 且要能在 user 段落找到、使用者的純確認只能弱化增強、重述不算增強 | 記憶系統的**設計決策**（非五大系統） |
| MAIGO（EMNLP 2026 / arXiv 2605.27186） | 2026 | 把 lost-in-conversation 部分歸因於 **self-contamination**：「intermediate assistant replies enter later context and carry early deviations forward」；middle turns 直接移除先前的 assistant 回覆 | **訓練／蒸餾**，不是產品記憶 |
| Mem0 changelog 2026-07-14 | 2026-07-14 | 實證的同類故障：assistant 第一人稱被當成使用者的陳述存入。修法是修 role，不是排除 | 產品 bug 修復 |
| 「AI models collapse when trained on recursively generated data」Nature | 2024-07 | 遞迴使用自身生成資料會退化 | **訓練**，與檢索無直接關係，只當背景 |

推論（非觀察）：五家都缺這一層，是因為檢索一律以「相關性」排序，沒有任何一家把「來源角色」放進檢索的預設條件。

## 7. 共同 vs 罕見

**共同（五家都有）**

1. 抽取後事實與原文分兩層存放，但**只有 Zep 把事實連回具體訊息**。
2. 用 `user_id`／`agent_id`／`session`／`thread` 做 scope 過濾。
3. 檢索按相關性排序，不按來源可信度。
4. 記憶寫入由模型自己決定（Mem0 的 background 抽取是例外方向）。
5. 更新多為就地覆寫。

**罕見（只有一家或沒有）**

1. 逐訊息級 provenance 清單：只有 Zep（`episode_uuids`）。
2. bi-temporal 失效（`valid_at`／`invalid_at`／`expired_at`）：只有 Zep/Graphiti。
3. 可查的變更史：Mem0 `history` 表、Letta git、OpenAI 產品層 version history——但都不是「這條被哪條取代」的查詢介面。
4. **confidence 欄位：零。** 只有 LangMem 的提示詞慣例與 tensemem 的設計。
5. **自我輸出排除：零。** 只有 tensemem（記憶設計）與 MAIGO（訓練）。

## 8. 未定與衝突

- **OpenAI 的 schema 完全不可得。** 說明頁只描述 UI，沒有欄位名；無法確認 saved memory 是否記錄來源 chat id。能確定這件事的證據是官方 API 文件或系統卡，目前都不存在。
- **Mem0 是否可用 `attributed_to` 當檢索過濾條件**：payload 有這個鍵，`filters` 走 metadata 過濾，理論上可用，但**文件沒有寫**，我沒有實測。可確定的是沒有任何預設排除。
- **Letta `conversation_search` 的 `roles` 預設值**取自 archive 分支原始碼（`None`）。現行 Letta Code 的 `letta messages search` 是否同樣預設含 assistant，文件未寫明。
- Zep 文件 v4 的 `episode_uuids` 與 Graphiti core 的 `episodes` 是同一概念、不同層的命名；兩者我都讀過，但沒有找到官方對應說明。

## 9. 對決策的意義

只陳述證據支持的推論，選擇權留给 `plan`／`architect`：

1. `mind` 目前的 `source_session` 已嚴於 Letta、Mem0、LangMem 的來源欄位；**唯一比它細的是 Zep 的逐訊息清單**。`append_turn` 已有 `seq`（`memory.md`），要做到訊息級在本地是可行動的。
2. 沒有任何一家可直接照抄「自我輸出排除」。要做的話，唯二的書面規格是 tensemem ADR 0007（記憶設計）與 MAIGO（訓練），前者才對應本專案的問題。
3. 「事實 vs 原文」的分層五家都有共識；本專案 `doc` 表 + `body` 原文的形狀與此一致。
