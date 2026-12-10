# 양자내성암호: 표준, 빅테크 전환, GitHub 구현체와 몰디 적용

확인 기준: 2026-12-10. 공식 표준·정부 지침·기업 원문을 우선 확인했다. 알고리즘 표준, 구현 라이브러리, 제품의 실제 배포, 향후 전환 계획을 구분한다.

## 무엇을 바꾸는가

- **주요 전환 대상은 RSA·ECC 기반 키 교환과 전자서명이다.** 충분한 규모의 양자컴퓨터에서 Shor 알고리즘은 이들이 의존하는 수학 문제를 풀 수 있다. NIST 최종 IR 8547은 ECDSA·EdDSA·RSA 서명과 유한체/타원곡선 DH·MQV, RSA 키 설정을 전환 대상으로 열거한다. RSA 키 길이를 늘리는 것만으로 양자내성을 얻지는 못한다. [NIST IR 8547, §2·§4, 2026-10](https://nvlpubs.nist.gov/nistpubs/ir/2026/NIST.IR.8547.pdf)
- **AES-256, SHA-256 계열 해시, 비밀번호 해시를 RSA와 같은 이유로 전부 교체하는 작업은 아니다.** NIST는 대칭키·해시를 별도로 평가하며 AES-256을 보안 범주 5로 제시한다. 비밀번호 저장은 적절한 salt·비용 계수를 갖춘 전용 비밀번호 해시와 온라인 시도 제한으로 다룬다. ML-KEM은 비밀번호 해시의 대체품이 아니다. 다만 비밀번호를 전송하는 TLS의 키 교환·인증 경로는 PQC 전환 대상이 될 수 있다. [IR 8547, §4.1.3](https://nvlpubs.nist.gov/nistpubs/ir/2026/NIST.IR.8547.pdf), [NIST PQC FAQ](https://csrc.nist.gov/projects/post-quantum-cryptography/faqs), [NIST SP 800-63B-4, §3.1.1.2](https://pages.nist.gov/800-63-4/sp800-63b.html)
- **지금 수집하고 나중에 복호화하는 위협(HNDL)** 때문에 오래 비밀이어야 할 통신은 양자컴퓨터 등장 전부터 바꿔야 한다. 현재 암호문을 모아 미래에 공개키 기반 키 설정을 깨는 위협이다. 전자서명은 같은 의미의 HNDL 대상은 아니지만, 인증·소프트웨어 배포·PKI 전환 기간 때문에 별도 준비가 필요하다. [NIST 설명](https://www.nist.gov/cybersecurity/what-post-quantum-cryptography), [IR 8547, §3.1](https://nvlpubs.nist.gov/nistpubs/ir/2026/NIST.IR.8547.pdf)

## NIST 표준: 확정과 개발 중을 구분

| 이름 | 역할 | 확인한 상태 |
| --- | --- | --- |
| ML-KEM / FIPS 203 | 공유 비밀키를 설정하는 KEM, CRYSTALS-Kyber 계열 | **2024-08-13 최종 표준**. 데이터 전체를 직접 암호화하는 비밀번호 해시나 대칭암호가 아니다. [FIPS 203](https://csrc.nist.gov/pubs/fips/203/final) |
| ML-DSA / FIPS 204 | 전자서명, CRYSTALS-Dilithium 계열 | **2024-08-13 최종 표준**. [FIPS 204](https://csrc.nist.gov/pubs/fips/204/final) |
| SLH-DSA / FIPS 205 | 상태 없는 해시 기반 전자서명, SPHINCS+ 계열 | **2024-08-13 최종 표준**. [FIPS 205](https://csrc.nist.gov/pubs/fips/205/final) |
| HQC | ML-KEM과 다른 계열의 대안 KEM | **2025-03-11 표준화 대상 선정**, 최종 표준은 아직 아니다. 2026-12-09 갱신 NIST 프로젝트 페이지도 표준화 진행 중으로 표시한다. 2027 최종화는 선정 발표 당시의 목표다. [선정 공지](https://www.nist.gov/news-events/news/2025/03/nist-selects-hqc-fifth-algorithm-post-quantum-encryption), [NIST 현재 현황](https://csrc.nist.gov/projects/post-quantum-cryptography) |
| FN-DSA / Falcon 계열 | 추가 전자서명 | **FIPS 206으로 개발 중**, 최종 표준은 아직 아니다. 2026-12-09 갱신 NIST 프로젝트 페이지와 2026-10 최종 IR 8547이 이를 뒷받침한다. 이미 확정된 FIPS 204·205와 같은 상태로 표시하면 안 된다. [NIST 현재 현황](https://csrc.nist.gov/projects/post-quantum-cryptography), [IR 8547, §2.1.1](https://nvlpubs.nist.gov/nistpubs/ir/2026/NIST.IR.8547.pdf) |

표준이 확정됐다는 사실과 특정 GitHub 구현이 감사·검증됐다는 사실은 별개다. NIST 알고리즘을 구현했다는 문구만으로 제품의 FIPS 140 검증, 안전한 키 관리, 프로토콜 상호운용성까지 확인되지는 않는다. IR 8547도 알고리즘 표준, 모듈 검증, 라이브러리, 프로토콜, 애플리케이션의 전환을 따로 다룬다. [IR 8547, §2.2·§4](https://nvlpubs.nist.gov/nistpubs/ir/2026/NIST.IR.8547.pdf)

## 2030·2035는 누구에게 적용되는가

- **NIST IR 8547은 이제 2024 초안만 존재하는 문서가 아니다.** 2026년 10월 최종 PDF를 직접 확인했다. 표지는 October 2026, 편집위원회 승인일은 2026-10-21이다. 페이지 발행일과 검색 메타데이터의 하루 차이는 판단에 쓰지 않고 월 단위로 기록한다. [최종 PDF](https://nvlpubs.nist.gov/nistpubs/ir/2026/NIST.IR.8547.pdf)
- **일반 전환표:** 최종본 §4와 표 2·4는 양자에 취약한 공개키 암호를 **2030년 이후 deprecated, 2035년 이후 NIST 표준·지침에서 disallowed**로 전환한다고 명시한다. deprecated는 즉시 금지를 뜻하지 않으며, 제한된 이행 기간 동안 위험 평가를 전제로 사용 가능한 상태다. “전 세계 모든 회사가 2030년에 모든 암호를 금지해야 한다”는 해석은 틀리다. [IR 8547, §4·§4.1](https://nvlpubs.nist.gov/nistpubs/ir/2026/NIST.IR.8547.pdf)
- **미국 연방 고위험·고가치 시스템은 더 빠른 별도 일정:** 최종본은 EO 14412와 OMB M-26-15에 따라 고가치 자산, FIPS 199의 high 영향도 시스템 및 우선순위 민감 시스템의 **키 설정을 2030-12-31까지, 전자서명을 2031-12-31까지** 전환하도록 설명한다. 연방 시스템 TLS 1.3 지원 기한도 **2030-01-02**로 구분한다. 이 기한을 민간 전체의 법정 기한으로 일반화하지 않는다. [IR 8547, §4](https://nvlpubs.nist.gov/nistpubs/ir/2026/NIST.IR.8547.pdf), [OMB M-26-15, 2026-06-24](https://www.whitehouse.gov/wp-content/uploads/2026/06/M-26-15-Execution-of-the-Migration-to-Post-Quantum-Cryptography.pdf)
- **NSA CNSA 2.0:** 국가안보시스템(NSS)을 위한 지침이다. 2026-10 v2.2 FAQ는 신규 조달 2027-01-01, CNSA 2.0 미지원 장비·서비스 단계적 퇴출 2030-12-31, CNSA 2.0 알고리즘 사용 2031-12-31 등의 일정을 예외·프로파일 조건과 함께 설명한다. CSfC 등록 솔루션의 2030 일정 역시 별도 프로그램 범위다. [NSA CNSA FAQ v2.2](https://media.defense.gov/2022/Sep/07/2003071836/-1/-1/0/CSI_CNSA_2.0__FAQ_v2.2.PDF), [NSA CSfC 일정](https://www.nsa.gov/Resources/CNSA-Suite)
- **최신성 한계:** 2026-12-02 NSA/CISA 공동 발표와 12-03 NIST 성명은 전환 가속을 추가로 촉구한다. 따라서 과거 2035 목표를 “그때까지 기다려도 된다”는 권고로 읽지 않는다. 이번 노트는 해당 성명으로 모든 프로그램의 세부 기한이 일괄 변경됐다고 단정하지 않는다. [CISA 공동 성명](https://www.cisa.gov/news-events/news/joint-statement-recent-advances-cryptographic-and-cybersecurity-capabilities), [NIST 2026-12-03 성명](https://www.nist.gov/pqc/nist-statement-implications-recent-research-cryptographic-security)

## 기업 사례: 배포 사실과 계획

| 회사 | 공식 원문으로 확인한 배포·지원 | 계획·범위 제한 |
| --- | --- | --- |
| Google | Chrome 131 안정판은 **2024-11-12** 출시됐고 TLS 키 교환을 표준 ML-KEM 기반으로 전환했다. Google의 **2025-10** 글은 내부 키 교환을 ML-KEM으로 전환했다고 설명한다. **2026-08-11** 공식 로드맵은 ALTS의 2025 완료, application/proxy load balancing 및 API endpoints의 2026 완료를 구분해 표시한다. [Chrome 131](https://developer.chrome.com/release-notes/131), [Google 2025 배포 현황](https://cloud.google.com/blog/products/identity-security/how-were-helping-customers-prepare-for-a-quantum-safe-future), [2026 로드맵](https://cloud.google.com/blog/products/identity-security/pqc-in-plaintext-google-clouds-post-quantum-cryptography-roadmap) | 지원 서버와의 협상이 필요하다. VPN·Interconnect·SSH·SDK 등 로드맵 항목은 완료 표기가 없는 한 2026/2027 계획으로 읽는다. 모든 인증서·서명과 모든 고객 워크로드가 이미 전환됐다는 뜻은 아니다. |
| Microsoft | **2024-09-09** SymCrypt PQC 지원 발표 이후 **2025-11-18** Microsoft 플랫폼 PQC API 일반 제공(GA), **2026-07-14** ASP.NET/Kestrel/Schannel의 TLS 1.3 PQC GA 발표가 각각 존재한다. [SymCrypt](https://techcommunity.microsoft.com/blog/microsoft-security-blog/microsofts-quantum-resistant-cryptography-is-here/4238780), [API GA](https://techcommunity.microsoft.com/blog/microsoft-security-blog/post-quantum-cryptography-apis-now-generally-available-on-microsoft-platforms/4469093), [TLS GA](https://techcommunity.microsoft.com/blog/post-quantum-crypto-tech-blog/asp-net-kestrel-and-schannel-ga-with-tls-1-3-post-quantum-cryptography/4536649) | 라이브러리 구현, Windows API 지원, TLS 지원을 같은 시점의 일로 합치지 않는다. Schannel 하이브리드 TLS 1.3은 기본값이 꺼져 있으며 GA도 모든 기존 Windows 설치와 Azure 서비스가 자동 전환됐다는 증거는 아니다. |
| Cloudflare | TLS 1.3 방문자→edge의 하이브리드 키 교환 지원은 **2022-10-03** 공개됐다. 현재 공식 제품 표는 해당 경로의 **X25519MLKEM768 키 교환은 지원, PQ 서명은 계획**으로 구분한다. **2026-12-03** 글은 당시 브라우저 연결의 73%가 PQ 암호화를 사용한다고 보고한다. [최초 공지](https://blog.cloudflare.com/post-quantum-for-all/), [제품별 현재 상태](https://developers.cloudflare.com/ssl/post-quantum-cryptography/pqc-cloudflare-products/), [2026-12-03 공지](https://blog.cloudflare.com/project-quantum-leap/) | 같은 12월 공지는 전면 전환 목표를 2029에서 **2027로 앞당긴 계획**이다. 73%는 당시 관측치이며 현재 실측값으로 재사용하지 않는다. 기존 인증서 사용과 키 교환 PQ 전환을 구분해야 한다. |

Apple은 2024-02-21 PQ3 발표에서 지원 OS 출시와 함께 iMessage에 단계적으로 도입한다고 설명했고, 2026-01-28 플랫폼 보안 가이드는 iOS/iPadOS 17.4, macOS 14.4, watchOS 10.4에 배포됐다고 확인한다. 이는 iMessage 프로토콜의 사례다. [발표](https://security.apple.com/blog/imessage-pq3/), [배포를 확인하는 플랫폼 보안 가이드](https://support.apple.com/guide/security/quantum-secure-cryptography-apple-devices-secc7c82e533/web)

AWS의 **2025-04-07** 공지는 KMS·ACM·Secrets Manager의 지정된 비FIPS 엔드포인트에 ML-KEM 하이브리드 TLS를 배포했다고 설명하고, 클라이언트/SDK도 이를 제안하도록 갱신해야 한다고 명시한다. 해당 글은 2026-11-11 갱신에서 최신 서비스 지원표를 별도로 안내하므로, 이 세 서비스 목록을 AWS 전체의 최신 지원 범위로 단정하지 않는다. 별도로 KMS 자체의 ML-DSA 서명 키는 **2025-06-13**, ML-KEM 캡슐화 키는 **2026-10-26** 출시됐다. API 통신 TLS와 KMS 키 기능은 별개다. [TLS 배포](https://aws.amazon.com/blogs/security/ml-kem-post-quantum-tls-now-supported-in-aws-kms-acm-and-secrets-manager/), [현재 준비 현황](https://aws.amazon.com/security/post-quantum-cryptography/aws-pq-readiness-confidentiality/), [ML-DSA 키](https://aws.amazon.com/about-aws/whats-new/2025/06/aws-kms-post-quantum-ml-dsa-digital-signatures/), [ML-KEM 키](https://aws.amazon.com/about-aws/whats-new/2026/10/kms-ml-kem-post-quantum/)

## 확인 범위

공식 문서의 발표·지원 상태를 조사했다. 어떤 기업의 실제 네트워크에서 TLS 협상 패킷을 수집하거나, 모든 제품·리전을 실측한 결과는 아니다. 구체적인 서비스 적용 판단은 서버·클라이언트·프록시·인증서·KMS·SDK를 함께 확인해야 한다.

## GitHub 구현체 비교 — 2026-12-10 직접 확인

GitHub REST의 저장소 메타데이터·릴리스와 기본 브랜치 README를 대조했다. 별 개수 대신 목적, 표준 지원, 유지보수 상태, 운영 사용에 관한 저자의 안내를 기준으로 분류했다. 최신 버전은 조사 시점의 스냅샷이며, 설치 권고 버전은 실제 배포판 지원·보안 공지·상호운용성을 함께 검토해서 정해야 한다.

| 구현체 | 확인된 용도와 상태 | 판단 |
|---|---|---|
| [OpenSSL](https://github.com/openssl/openssl) | 3.5부터 ML-KEM·ML-DSA·SLH-DSA를 기본 provider에서 지원하고, TLS 기본 그룹에 하이브리드 PQC를 포함. [공식 변경 기록](https://github.com/openssl/openssl/blob/master/NEWS.md). 2026-12-01 릴리스로 [4.1.1](https://github.com/openssl/openssl/releases/tag/openssl-4.1.1), [4.0.4](https://github.com/openssl/openssl/releases/tag/openssl-4.0.4), [3.5.10](https://github.com/openssl/openssl/releases/tag/openssl-3.5.10)을 확인. | 일반 서버/TLS 스택에서 먼저 검토할 기반. 알고리즘 지원이 모든 프로토콜·인증서·의존 클라이언트 지원을 의미하지는 않는다. |
| [PQ Code Package / mlkem-native](https://github.com/pq-code-package/mlkem-native), [mldsa-native](https://github.com/pq-code-package/mldsa-native) | Linux Foundation PQCA 지원. ML-KEM·ML-DSA C 구현. 양쪽 모두 [v2.1.0](https://github.com/pq-code-package/mlkem-native/releases/tag/v2.1.0) 릴리스 2026-11-26. README가 검증 범위와 제한을 명시. mlkem-native는 AWS-LC·liboqs·rustls를 통한 사용을 명시. | 암호 라이브러리·제품 내부 통합의 유력 후보. 웹 서비스 개발자가 직접 프로토콜을 조립하기 위한 완성품은 아니다. |
| [Open Quantum Safe / liboqs](https://github.com/open-quantum-safe/liboqs), [oqs-provider](https://github.com/open-quantum-safe/oqs-provider) | 각각 [0.17.0](https://github.com/open-quantum-safe/liboqs/releases/tag/0.17.0), [0.12.0](https://github.com/open-quantum-safe/oqs-provider/releases/tag/0.12.0) 확인. 다양한 PQ 알고리즘 및 OpenSSL 실험용 통합. 양쪽 README 모두 운영 환경·민감 데이터 보호 용도로 의존하지 말라는 경고를 명시. | 알고리즘 비교·실험·상호운용성 검토용. 운영 서비스의 기본 라이브러리로 바로 채택하는 추천은 하지 않는다. |
| [AWS-LC](https://github.com/aws/aws-lc) | AWS 관리 범용 암호 라이브러리. [PQ 문서](https://github.com/aws/aws-lc/blob/main/crypto/fipsmodule/PQREADME.md)가 ML-KEM, ML-DSA 및 하이브리드 TLS를 설명. [v5.16.0](https://github.com/aws/aws-lc/releases/tag/v5.16.0) 2026-12-08 확인. | AWS 및 관련 TLS 런타임 통합에서 검토. Python 패키지 하나를 바꾸는 방식으로 자동 도입되지는 않는다. |
| [Cloudflare CIRCL](https://github.com/cloudflare/circl) | Go 암호 라이브러리. ML-KEM·ML-DSA·SLH-DSA 지원. README는 일부 실험적 구성요소와 API 변경 가능성을 경고. [v1.6.5](https://github.com/cloudflare/circl/releases/tag/v1.6.5) 2026-08-05 확인. | Go의 알고리즘 구현·연구 참고. 필요한 알고리즘별 안정성 및 의존 경로를 평가한다. |
| [age](https://github.com/FiloSottile/age) | 파일 암호화 도구 및 Go 라이브러리. [v1.4.0](https://github.com/FiloSottile/age/releases/tag/v1.4.0), 2026-12-01부터 키 생성은 PQ가 기본이며 기존 비-PQ 키 사용에 경고. PQ 지원 자체는 v1.3.0부터. | 장기 보관 파일·백업 전달의 별도 후보. DB 필드 암호화나 회원 로그인 시스템의 대체재는 아니다. |
| [PQClean](https://github.com/PQClean/PQClean) | 저장소 메타데이터 archived=true 및 README의 종료·읽기 전용 공지를 확인. 유지보수 구현체로 PQ Code Package를 안내. | 과거 자료·구현 비교 참고. 신규 의존성의 기본 후보에서 제외. |

추가 주의사항:

- [slhdsa-c](https://github.com/pq-code-package/slhdsa-c)는 같은 PQ Code Package에 속하지만, README에 아직 개발 중이며 운영·민감 데이터 보호에 사용하지 말라는 경고가 있다. 같은 조직 소속 프로젝트의 성숙도를 동일하게 취급하지 않는다.
- [BoringSSL](https://github.com/google/boringssl)은 Google의 실제 배포 기반을 이해하는 자료다. README는 일반적인 외부 의존을 권하지 않고 API/ABI 안정성을 보장하지 않는다고 명시한다.
- [liboqs-python](https://github.com/open-quantum-safe/liboqs-python)은 Python에서 실험하기 편한 wrapper지만 기반 liboqs의 프로토타이핑 목적을 그대로 가진다.
- [oqs-provider의 OpenSSL 3.5+ 안내](https://github.com/open-quantum-safe/oqs-provider#using-with-openssl--35)는 OpenSSL 기본 provider가 구현한 동일 알고리즘을 provider 쪽에서 비활성화한다고 설명한다. 표준 알고리즘을 사용하기 위해 provider를 추가 설치해야 한다는 전제는 현재 맞지 않는다.
- NIST 알고리즘 표준 준수, 특정 모듈 버전의 FIPS 140 검증, 제품 전체 통신 경로의 PQ 보호는 서로 다른 확인 항목이다.

## 몰디에 연결해서 보면

아래는 현재 체크아웃 소스 검토 결과다. 배포 서버·CDN·Ingress·실제 TLS 협상·DB 설정을 조회하거나 변경하지 않았으므로 운영 환경의 상태를 보증하지 않는다.

| 영역 | 소스에서 관찰한 상태 | PQC 관점의 해석 |
|---|---|---|
| 비밀번호 | [password.py](../../backend/app/auth/password.py)의 bcrypt, cost 12 | 공개키 암호의 RSA/ECC 전환과는 다른 문제다. ML-KEM은 비밀번호 해시 대체 함수가 아니다. 계정 복구·로그인 방어·해시 정책은 별도 검토한다. |
| 로그인 토큰 | [config.py](../../backend/app/config.py)의 기본 jwt_algorithm=HS256, [jwt.py](../../backend/app/auth/jwt.py)가 설정값으로 서명 | 기본값은 HMAC 기반 대칭키 방식이다. 실제 운영 설정과 키의 엔트로피·보관·회전을 확인해야 하며 RSA/ECDSA와 같은 범주로 단정하지 않는다. |
| 외부 서비스 자격증명 | [cipher.py](../../backend/app/security/cipher.py)의 AES-256-GCM과 HKDF-SHA256 | 양자 위협 때문에 곧바로 ML-KEM으로 교체할 영역은 아니다. 데이터 보호는 대칭키 암호가 맡고, 필요한 경우 키 전달·공유 방식에 PQ KEM을 결합한다. |
| 회사별 데이터 키 | [key_provider.py](../../backend/app/security/key_provider.py)의 AES-256-GCM wrapping, 로컬 키 공급자 구현 | 키 관리·회전·복구·저장 경계도 중요하다. 새 PQ 라이브러리 도입만으로 해결되는 문제가 아니다. |
| 내부 TLS 인증서 | [internal-tls-certs.sh](../../scripts/internal-tls-certs.sh)의 평가용 CA·서버 키 생성은 RSA-3072 | 공개키 전환 후보로 목록화한다. 운영 지침은 회사 CA 사용이 원칙이며 이 스크립트는 평가 환경용이므로 실제 운영 인증서가 RSA라고 단정하지 않는다. |
| 통신 구간 | [internal_tls_check.py](../../backend/app/security/internal_tls_check.py)는 운영 환경의 TLS·인증서 검증 요구를 확인 | 이것만으로 하이브리드 PQ 키 교환 여부를 알 수 없다. CDN/Ingress→앱, 앱→DB/LLM/MCP/SSO 등 각 TLS 종단과 클라이언트를 확인해야 한다. |

### 제안하는 적용 순서 — 아직 구현하지 않음

1. **암호 사용 목록과 보호 기간 정리:** 공개키 암호·TLS 종단·SSO/JWKS·인증서·외부 API·백업·암호화 키를 목록화한다. 장기간 비밀을 유지해야 하는 전송 데이터를 우선 식별한다.
2. **통신부터 검토:** 현재 CDN/Ingress/로드밸런서와 각 클라이언트 런타임이 유지보수되는 표준 하이브리드 TLS를 지원하는지 확인한다. 브라우저 구간만 바꾼 결과를 전체 경로의 PQ 보호로 표시하지 않는다.
3. **키 교환과 인증서를 구분:** 하이브리드 ML-KEM으로 세션 키를 보호해도 기존 RSA/ECDSA 인증서 서명이 자동으로 PQ 서명으로 바뀌지는 않는다. PKI/SSO 전환은 제품·프로토콜 상호운용성과 함께 계획한다.
4. **저장 암호화는 별도 판단:** AES-256 기반 구조의 키 보관·백업·회전·복구를 먼저 평가한다. 장기 파일 전달에 필요하면 age의 PQ 키를 별도 PoC 후보로 삼는다.
5. **계정 보안은 병행:** 비밀번호 찾기·이메일 인증·MFA 같은 제품 보완과 PQC 전환을 혼동하지 않는다.

도입을 진행한다면 기존 키·암호문·토큰·인증서·장기 실행 작업을 함께 보존·전환할 수 있는 마이그레이션과 롤백 검증이 필요하다. 이번 작업에서는 제품 소스 변경, 암호 알고리즘 교체, 라이브러리 설치, 배포 변경을 하지 않았다.

