# dlpc-mcp 설계 문서

- 작성일: 2026-12-04
- 상태: 승인됨 (2026-12-04, 서버 생성 포함)

## 1. 의도

국민대학교 딥러닝 프라이빗 클라우드(DLPC, `https://dlpc.cs.kookmin.ac.kr`)를 Colab MCP처럼 Claude에서 쓸 수 있게 한다. 사용자가 말로 요청하면 DLPC의 GPU에서 코드가 돌고 결과가 돌아온다.

```
"내 PyTorch 서버 켜서 train.py 돌려줘"
 → 서버 목록 확인 → 서버 켜기 → 파일 올리기 → 실행 → 출력 확인 → 서버 끄기
```

## 2. 범위

### 목표 (첫 버전)

- 서버 목록과 상태 보기
- 새 서버 생성 (2026-12-04 서버 생성 실험 뒤 추가 제안, 승인 대기)
- 기존 서버 켜기와 끄기
- 실행 중인 서버에서 Python 코드와 셸 명령 실행
- 서버의 파일 목록, 업로드, 다운로드

### 이번에 하지 않는 것

- 기존 서버의 CPU/GPU 수 변경
- 서버 삭제(숨기기)
- 노트북 셀 편집
- 저장소(filesystem) 관리
- JupyterHub 방식, 원격 접속 방식 등 기본 Jupyter Lab이 아닌 서버에서의 실행
- 여러 사용자를 위한 호스팅

### 이렇게 되면 실패

- 실행 중인 작업이 의도 없이 재시작되거나 끊긴다
- 서버가 삭제되거나 목록에서 사라진다
- 비밀번호나 로그인 쿠키가 저장소, 로그, 도구 응답에 노출된다
- 실패했는데 성공한 것처럼 보고한다

## 3. 확인한 사실과 추정

2026-12-04에 로그인된 웹 화면에서 GET 요청과 프런트엔드 JavaScript를 읽어 확인했다. 서버를 만들거나 켜거나 끄지 않았다. 공개 API 문서는 확인하지 못했다.

### DLPC API (`/api/v1`)

| 용도 | 요청 | 근거 |
|---|---|---|
| 내 정보 | `GET /user/0/` | 응답 확인 |
| 서버 목록 | `GET /job/?pgsz=25` | 응답 확인 |
| 서버 상세 | `GET /job/{id}/` | 응답 확인 |
| 작업 상세 | `GET /task/{latestTask}/` | 응답 확인 |
| 서버 이벤트 | `GET /job/{id}/event/` | 코드에서 확인 |
| 서버 켜기 | `POST /job/{id}/restart/` (본문 `{}`) | 코드에서 확인 |
| 서버 끄기 | `DELETE /job/{id}/` | 코드에서 확인 (`cancelOrStopJob`) |
| 서버 숨기기 | `DELETE /job/{id}/` + `xDeleteMethod: HIDE` | 코드에서 확인 (`trashJob`). **사용 금지** |
| 저장소 목록 | `GET /filesystem/` | 응답 확인 |

- 서버(job) 응답 필드: `id, name, status, style, cpuCores, gpuCores, environs, filesystems, latestTask, requested, modified, isCancelled, isError, isSuccessful` 등. 목록 응답은 `count, total, links, results` 형태다.
- 상태 문자열로 `stopped`를 확인했다. 다른 값은 구현 중에 확인한다.
- 목록 응답의 `environs`에는 `start-application`이 없는데 상세 응답에는 있는 서버가 있었다. 실행 방식은 상세 응답으로 판단한다. 확인한 서버 3개(id 4192, 4196, 4198)의 상세 값은 `jupyter`였다.
- 같은 날 처음에는 목록에 서버 6개가 보였고, 이후 확인에서는 0개였다. 그때도 id로 상세 조회하면 `stopped`로 응답했다. 원인은 확인하지 못했다 (숨기기 처리로 추정).
- `environs`의 `start-application` 값이 없거나 `jupyter`면 웹 화면은 Jupyter Lab으로 연다. `jupyter-hub`와 그 밖의 값은 다른 화면으로 연다.
- 쓰기 요청에는 `csrftoken` 쿠키 값을 `X-CSRFToken` 헤더로 보낸다 (코드에서 확인).

### 노트북 서버

- 웹 화면은 노트북을 `/notebook/J{jobId}/...` 아래에서 연다. 로그아웃 경로는 `/notebook/J{jobId}/logout`이다.
- 프런트엔드에 Jupyter 커널 API(커널 생성, 조회, 중단, 재시작, 삭제) 호출이 있고, `_xsrf` 쿠키를 `X-XSRFToken` 헤더 또는 `_xsrf` 쿼리로 보낸다.

### 서버 생성 실험 (2026-12-04, 서버 id 4200)

- 웹의 "서버 생성"에서 PyTorch 최신, 4 vCPU, GPU 0, Python, 개인(연구)로 생성에 성공했다. 약관 동의 단계는 없었다.
- 생성된 값: `style=interactive`, `container-image=dlpc/pytorch:2.14.0-cuda13.3-ubuntu24.04`, `start-application=jupyter`, 저장소 3개 마운트. 생성 요청(`POST /job/`)의 본문은 잡지 못했다.
- 상태 흐름: 태스크 `대기 → 할당 → 연결중`, 컨테이너 `대기 → 생성 → 초기화중`. API의 job 상태는 `connecting`, 컨테이너 상태는 `initializing`이었고, 5분이 지나도 같았다.
- `GET /container/{id}/`로 컨테이너 상태와 접속 지점(`http/notebook` 8888, `http/webide` 8889, `ssh` 22)을 볼 수 있다.
- 초기화 중에는 `/notebook/J{id}/...`가 HTTP 500을 돌려준다.
- 웹 화면은 상태가 바로 갱신되지 않아 새로고침해야 반영된다 (사용자 확인). MCP는 상태를 볼 때마다 API를 새로 조회한다.

### API 자체 설명 (2026-12-04, GET/OPTIONS로 확인)

- `GET /api/v1/`이 엔드포인트 목록(`user, social, agent, node, job, task, key, filesystem, container, ticket, license, site`)을 돌려주고, `OPTIONS`가 설명과 입력 형식을 돌려준다.
- `POST /job/`(생성) 필드: `cpuCores`(1~64 중 선택지, 필수), `gpuCores`(0~12, 필수), `style`(`interactive|batch|cluster/interactive|cluster/batch`, 필수), `environs`(필수), `user`(필수), `name`. `environs`의 형식은 상세 응답의 `{name, value}` 목록으로 추정한다.
- `DELETE /job/{id}/`는 설명상 "작업을 중단"한다. `restart`는 마지막 태스크가 끝나지 않았으면 실패한다. `PATCH`로는 `gpuCores, cpuCores, name`만 바꿀 수 있다.
- `/key/`는 "원격 접근키" API다 (`container_ssh_key` 등). 컨테이너에는 `ssh`(22) 접속 지점이 있다. 로컬에서 SSH로 접속하는 주소와 방법은 확인하지 못했다.
- 개인용 API 토큰 발급 엔드포인트는 찾지 못했다. 프런트엔드 코드의 `/jwt/*`는 `OPTIONS`에 404였다. 쿠키 없이 `/job/`은 403, `/key/`는 401(`WWW-Authenticate: Agent`)이었다.

### 실행 중인 서버에서 확인 (2026-12-04, 서버 4200, CPU 2 / GPU 1)

로그인된 브라우저 안에서 확인했다.

- job 상태는 `connecting`에서 `running`으로 바뀐다. 다시 켠 시각(16:38:57)부터 Jupyter 시작(16:43:16)까지 약 4분 20초 걸렸다.
- `/notebook/J{id}/api/status`, `kernels`, `kernelspecs`, `contents`, `me`가 200을 돌려준다.
- 커널 생성(201), WebSocket `.../api/kernels/{id}/channels`로 코드 실행, 커널 삭제(204)가 된다. 쓰기 요청에는 `_xsrf` 쿠키(경로가 `/notebook/J{id}/` 아래) 값을 `X-XSRFToken` 헤더로 보냈다.
- Contents API로 파일 쓰기(201)와 읽기(200)가 된다. 루트는 홈 디렉터리다.
- 기본 커널 `python3`에는 `torch`가 없다. `pytorch-2.14.0-cuda13.3-py3.12` 커널에서는 CUDA GPU 연산이 됐다. 첫 `import torch`를 포함한 실행은 약 25초 안팎이 걸렸고, 20초 남짓의 제한으로는 한 번 시간 초과됐다.
- 커널 목록에는 `bash`, `zsh`도 있다.

### 브라우저 밖 점검 (2026-12-04, `scripts/probe.py`, 서버 4200)

- 저장한 `sessionid`, `csrftoken` 쿠키만으로 `/api/v1` 조회가 된다.
- `GET /notebook/J{id}/api/status`는 같은 쿠키로 200이다. `GET /notebook/J{id}/lab`을 한 번 부르면 경로가 `/notebook/J{id}/`인 `_xsrf` 쿠키를 받는다.
- 커널 생성 201, WebSocket(`Cookie`, `Origin` 헤더, 서브프로토콜 없음) 접속, `kernel_info_request` 뒤 `print(1)` 실행, 커널 삭제 204가 된다.

### 남은 미확인

- 로그인 세션의 유효 기간
- 서버를 껐다 켠 뒤 파일이 남는 위치
- API로 직접 생성(`POST /job/`), 켜기, 끄기 (웹 화면의 생성과 코드 확인까지만 했다)
- 로컬에서의 SSH 접속 가능 여부

## 4. 접근 방법

| 방법 | 장점 | 단점 |
|---|---|---|
| **A. API 직접 호출 (선택됨)**: 로컬 MCP가 DLPC API와 서버의 Jupyter를 호출 | 빠르고, 로그인 후에는 브라우저 화면이 필요 없음 | 비공식 API라 사이트가 바뀌면 깨질 수 있음 |
| B. 브라우저 자동화: MCP가 웹 화면을 대신 클릭 | 로그인과 화면 기능을 그대로 사용 | 느리고 화면 변경에 약함 |
| C. 서버 안 중계 프로그램: Colab MCP처럼 서버가 로컬에 연결 | 실행 환경을 자유롭게 제어 | 서버마다 설치 필요, 학교 네트워크에서 연결될지 모름 |

사용자가 A를 선택했다. 서버 관리 API가 확인됐고, 실행은 Jupyter 표준 방식을 쓸 수 있을 것으로 보기 때문이다.

## 5. 설계

### 5.1 형태

- Python 3.11 이상, `uv`로 관리, 로컬 stdio MCP 서버
- 라이브러리: 공식 `mcp` SDK, `httpx`, `websockets`, `playwright`(로그인에만 사용)
- 저장소: `mastic-choi/dlpc-mcp` (비공개)

### 5.2 구성

| 모듈 | 책임 |
|---|---|
| `auth` | 로그인 창 띄우기, 쿠키 저장·불러오기, 만료 감지 |
| `api` | DLPC `/api/v1` 호출 (서버 목록·상세·켜기·끄기·이벤트) |
| `jupyter` | 커널 실행과 파일 작업 |
| `server` | MCP 도구 정의, 입력 검사, 응답 정리 |

`api`와 `jupyter`는 MCP를 모른다. 각각 따로 테스트할 수 있어야 한다.

### 5.3 로그인

1. `login` 도구를 부르면 브라우저 창이 열린다.
2. 사용자가 K-CONNECT에서 직접 로그인한다. MCP는 학번과 비밀번호를 입력받지도 저장하지도 않는다.
3. 로그인이 끝나면 `dlpc.cs.kookmin.ac.kr` 쿠키만 `~/.config/dlpc-mcp/session.json`(권한 600)에 저장한다.
4. 요청이 로그인 화면으로 넘어가거나 인증 오류가 나면 "다시 로그인 필요"라고 알린다. 자동으로 다시 로그인하지 않는다.

### 5.4 도구

| 도구 | 입력 | 하는 일 |
|---|---|---|
| `login` | 없음 | 로그인 창을 열고 세션을 저장 |
| `list_servers` | 없음 | 모든 서버의 id, 이름, 상태, CPU, GPU, 이미지, 실행 방식 |
| `get_server` | `server_id` | 상세, 최근 작업 상태, 최근 이벤트 |
| `create_server` | `framework`, `cpu`, `gpu`, `name` | 개인용 Jupyter Lab 서버를 새로 생성 |
| `start_server` | `server_id`, `wait_seconds` | 정지 상태일 때만 켜고, Jupyter가 응답할 때까지 대기 |
| `stop_server` | `server_id` | 끄기 |
| `run_code` | `server_id`, `code`, `kernel`, `timeout_seconds` | 커널에서 Python 실행, 출력·오류 반환 |
| `run_command` | `server_id`, `command`, `background`, `timeout_seconds` | 셸 명령 실행 |
| `list_files` | `server_id`, `path` | 파일 목록 |
| `upload_file` | `server_id`, `local_path`, `remote_path`, `overwrite` | 올리기 |
| `download_file` | `server_id`, `remote_path`, `local_path`, `overwrite` | 내려받기 |

### 5.5 동작 규칙

- **생성:** `gpu`는 기본값 없이 반드시 지정한다. 이미지는 최신 버전, 용도는 개인(연구)로 한정한다. 생성 요청 본문은 구현 초반에 확인한다. 실패해도 자동으로 다시 생성하지 않는다.
- **커널 선택:** `kernel`을 지정하지 않으면 이미지의 프레임워크 커널(예: `pytorch-*`)을 쓰고, 없으면 서버의 기본 커널을 쓴다.
- **시작 대기:** 시작에 몇 분 걸릴 수 있으므로 기본 대기 시간은 10분으로 한다.
- **켜기:** 이미 실행 중이거나 시작 중이면 `restart`를 보내지 않고 현재 상태를 알린다. 켜면 GPU 자원을 점유한다는 점을 도구 설명에 적는다.
- **끄기:** `DELETE /job/{id}/`만 보낸다. `xDeleteMethod`는 어떤 경우에도 보내지 않는다. 이미 정지 상태면 아무 요청도 보내지 않는다. 자동으로 끄지 않는다.
- **대기 시간 초과:** 서버가 시간 안에 준비되지 않으면 실패가 아니라 현재 상태와 최근 이벤트를 돌려준다. 자동으로 끄지 않는다.
- **커널:** 서버마다 커널 하나를 만들어 다시 사용한다. 변수는 호출 사이에 유지된다. MCP가 만든 커널만 중단하거나 삭제한다.
- **실행 시간 초과:** 커널을 interrupt하고, 그때까지의 출력과 함께 시간 초과를 알린다.
- **오래 걸리는 작업:** `run_command`의 `background=true`는 명령을 서버에서 분리 실행하고 PID와 로그 파일 경로를 바로 돌려준다. 진행 상황은 `run_command`로 로그를 읽는다. MCP를 종료해도 작업은 계속된다.
- **동시 호출:** 같은 서버의 실행 요청은 순서대로 처리한다. MCP가 종료될 때 자신이 만든 커널은 삭제한다.
- **경로:** 원격 상대 경로는 Jupyter 루트 디렉터리를 기준으로 한다.
- **출력 크기:** 긴 출력은 뒷부분을 우선 남기고 잘렸다고 표시한다.
- **파일:** `overwrite=false`(기본)면 이미 있는 파일을 덮어쓰지 않는다. 대용량 전송 한계는 구현 중 확인해 도구 설명에 적는다.
- **지원하지 않는 서버:** 기본 Jupyter Lab이 아닌 서버에 실행·파일 도구를 쓰면 이유를 알려준다. 목록, 켜기, 끄기는 동작한다.
- **요청 빈도:** 학교 공용 서비스이므로 상태 확인은 3초 이상 간격으로 한다.

- **이용 규칙 (2026-12-04 추가):** 파일 전송 한도는 10MB다. 큰 파일은 서버에서 직접 받는다. 외부 중계 연결 금지, 토큰 미입력, 백업 안내를 MCP 안내문과 도구 설명에 적는다. 내 컴퓨터 경로는 절대 경로만 받는다.

### 5.6 오류

로그인 필요, 서버 없음, 서버가 꺼져 있음, 지원하지 않는 실행 방식, DLPC 응답 오류(상태 코드 포함), 예상과 다른 응답 형태(API 변경 가능성)를 구분해서 알린다. 쓰기 요청은 자동으로 재시도하지 않는다.

## 6. 진행 순서와 검증

1. **읽기 경로:** `login`, `list_servers`, `get_server`. 실제 계정으로 읽기 확인.
2. **실제 서버 확인:** 사용자 허락을 받고, 브라우저 밖의 Python에서 저장한 쿠키로 생성·실행·끄기를 확인한다. 안 되면 구현을 멈추고 설계를 다시 상의한다.
3. **생성·켜기·끄기, 실행, 파일 도구** 구현.
4. **전체 흐름 확인:** 켜기 → 올리기 → 실행 → 내려받기 → 끄기. 서버를 켜기 전에 사용자에게 알린다.
5. README에 설치 방법과 Claude Code 등록 방법 작성.

자동 테스트는 가짜 HTTP/WebSocket 응답으로 작성하고 실제 DLPC에 접속하지 않는다. 특히 "실행 중인 서버에 restart를 보내지 않음"과 "`xDeleteMethod`를 보내지 않음"은 테스트로 고정한다.

## 7. 구현자 재량

내부 파일 구조, 응답 문구와 형식, 대기·시간 초과의 기본값, 출력 자르기 길이, 테스트 도구.
