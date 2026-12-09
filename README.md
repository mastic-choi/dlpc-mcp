# dlpc-mcp

국민대학교 딥러닝 프라이빗 클라우드([DLPC](https://dlpc.cs.kookmin.ac.kr)) 서비스 MCP.
Claude에서 노트북 서버를 만들고, 켜고, 코드를 실행하고, 파일을 주고받고, 끕니다.

## 설치

Python 3.11 이상과 [uv](https://docs.astral.sh/uv/)가 필요합니다.

```bash
uv sync
```

로그인 창은 설치된 Google Chrome을 씁니다. Chrome이 없다면 아래를 한 번 실행합니다.

```bash
uv run playwright install chromium
```

Claude Code에 등록합니다 (`<저장소 경로>`를 바꿔 주세요).

```bash
claude mcp add dlpc -- uv run --directory <저장소 경로> dlpc-mcp
```

처음에는 "DLPC에 로그인해 줘"라고 요청해 열리는 창에서 직접 로그인합니다.

## 도구

| 도구 | 하는 일 |
|---|---|
| `login` | 로그인 창을 열고 세션을 저장 |
| `list_servers`, `get_server` | 서버 목록, 상세, 최근 이벤트, 켜진 지 얼마나 됐는지 |
| `create_server` | 개인용 Jupyter Lab 서버 생성 (framework, cpu, gpu) |
| `start_server`, `stop_server` | 켜기, 끄기 |
| `run_code` | Python 코드 실행 |
| `run_command` | 셸 명령 실행 (`background=true` 지원) |
| `job_status` | background 작업의 상태(running/finished/dead), 종료 코드, 로그 끝부분. `wait_seconds`로 끝날 때까지 대기 |
| `list_files`, `upload_file`, `download_file` | 파일 목록과 전송 (파일당 10MB, 로컬은 절대 경로, 올릴 때 상위 폴더 자동 생성, 숨김 경로는 불가) |

## 주의

- 공개 문서가 없는 API를 사용합니다. DLPC가 바뀌면 동작하지 않을 수 있습니다.
- GPU 서버는 끌 때까지 자원을 점유합니다. MCP는 서버를 자동으로 끄지 않습니다.
- 서버를 끄면 실행 중인 작업이 사라집니다. MCP에는 서버 삭제 기능이 없습니다.
- 로그인 쿠키는 `~/.config/dlpc-mcp/session.json`(권한 600)에만 저장합니다. 비밀번호는 저장하지 않습니다.
- 서버 시작에는 몇 분이 걸릴 수 있습니다.
- 실행과 파일 도구는 기본 Jupyter Lab 서버만 지원합니다.
- foreground `run_command`가 시간 초과나 중단으로 끊기면 그 명령이 띄운 `&`/`nohup` 하위 작업도 함께 종료됩니다.
  그래서 foreground의 `nohup`은 거절합니다. 오래 걸리는 작업은 `background=true`를 쓰고 `job_status`로 확인합니다.
- 명령 셸에는 커널의 `MPLBACKEND=inline`을 넘기지 않습니다. 서버 이미지의 `_distutils_hack` 오류 문구는
  환경을 바꾸지 않고 결과에서 그 문구만 걸러냅니다.
- DLPC API는 작업 최대 실행 시간이나 자동 종료 조건을 알려 주지 않습니다. 관리자에게 확인하세요.

## DLPC 이용 시 지킬 것

- 교육과 연구 목적으로만 씁니다. 계정은 신청자 본인만 씁니다. 이용 기간은 최대 1학기이며 더 쓰려면 재신청하거나 연장합니다.
- 큰 파일은 JupyterLab 경로(이 MCP의 올리기·내려받기 포함)로 옮기지 않습니다. 다른 사용자의 네트워크를 방해합니다.
  서버에서 `git clone`, `huggingface-cli download`, `wget`, `gdown`으로 직접 받습니다.
- 관리자 허용을 확인하기 전에는 `code tunnel`, reverse SSH, cloudflared 같은 외부 중계 연결을 만들지 않습니다.
- 저장소의 파일은 손실될 수 있습니다. 코드와 결과는 Git 등에 백업합니다.
- 토큰은 코드와 Git에 넣지 않습니다. 서버 기본 `HF_ENDPOINT`는 학교 mirror(`http://repo.ai.gato:8090`, 암호화 없음)라 비공개 저장소에
  접근할 수 없고, 기본 `HF_HOME`은 `SHARED` 폴더라 거기에 로그인하면 token이 다른 사용자에게 보일 수 있습니다.
  token이 필요하면 서버 터미널에서 직접 다음처럼 로그인하고, 비공개 저장소를 쓸 때도 같은 두 변수를 지정합니다.

  ```bash
  HF_ENDPOINT=https://huggingface.co HF_TOKEN_PATH="$HOME/.cache/huggingface/token" hf auth login
  ```

## 확인 상태

2026-12-04 기준으로 목록 조회, 코드·명령 실행, 파일 전송, 백그라운드 작업은 실제 서버에서 확인했습니다.
2026-12-09에 사용 피드백 수정(nohup 거절, 환경 변수 정리, 폴더 자동 생성, `job_status`)도 실제 서버에서 확인했습니다.
MCP를 통한 **서버 생성·켜기·끄기는 아직 실제 API로 시험하지 않았습니다.**

## 개발

```bash
uv run pytest -q
```

테스트는 DLPC에 접속하지 않습니다. `scripts/probe.py`는 실제 서버를 점검하는 수동 스크립트입니다.
