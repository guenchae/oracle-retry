# Oracle 서버 재시도

GitHub Actions가 10분마다 Oracle Cloud의 A1 서버 생성을 재시도합니다. `ai-server`가 확인되면 완료 이슈를 만들고 워크플로를 비활성화합니다.

저장소의 **Settings → Secrets and variables → Actions**에 다음 저장소 비밀값을 등록하세요: `OCI_USER`, `OCI_FINGERPRINT`, `OCI_TENANCY`, `OCI_REGION`, `OCI_KEY`(PEM 개인키 전체), `SSH_PUB`(SSH 공개키 한 줄).

중단하려면 저장소의 **Actions**에서 `Oracle server retry` 워크플로를 비활성화하세요.
