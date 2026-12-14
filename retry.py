"""GitHub Actions에서 실행하는 Oracle A1 서버 생성 재시도 스크립트."""

import builtins
import datetime
import os
import re
import sys
import time


INSTANCE_NAME = "ai-server"
REQUIRED_ENV = (
    "OCI_USER",
    "OCI_FINGERPRINT",
    "OCI_TENANCY",
    "OCI_REGION",
    "OCI_KEY",
    "SSH_PUB",
)
KST = datetime.timezone(datetime.timedelta(hours=9))
STOP_REASON = ""


def log(message):
    builtins.print(f"{datetime.datetime.now(KST):%H:%M} {message}", flush=True)


def safe_message(message):
    """OCID를 가리고 외부 오류 메시지 길이를 제한한다."""
    sanitized = re.sub(r"ocid1\.[A-Za-z0-9._\-]+", "ocid1.***", str(message))
    for name in REQUIRED_ENV:
        secret = os.environ.get(name)
        if secret:
            sanitized = sanitized.replace(secret, "***")
    return sanitized[:200]


OCPU, MEMORY_GB = 2, 12
STOP_CODES = {"LimitExceeded", "QuotaExceeded", "NotAuthenticated", "NotAuthorizedOrNotFound", "InvalidParameter"}


def stop_with(message):
    global STOP_REASON
    STOP_REASON = safe_message(message).replace("\n", " ")
    log(f"중단: {STOP_REASON}")


def handle_service_error(error):
    code = getattr(error, "code", "") or ""
    status = getattr(error, "status", 0)
    text = getattr(error, "message", "") or ""
    if "capacity" in text.lower():
        log(f"자리 없음: {OCPU} OCPU/{MEMORY_GB}GB")
    elif status == 429 or code == "TooManyRequests":
        log("요청 과다(429): 다음 시도에서 다시 시도")
    elif code in STOP_CODES or status in (400, 401):
        stop_with(f"{status} {code}: {text}")
    else:
        log(safe_message(f"오류({status} {code}): {text}"))


def attempt():
    """서버를 확인하고 없으면 생성 요청을 한 번 보낸다."""
    try:
        import oci

        config = {
            "user": os.environ["OCI_USER"],
            "fingerprint": os.environ["OCI_FINGERPRINT"],
            "tenancy": os.environ["OCI_TENANCY"],
            "region": os.environ["OCI_REGION"],
            "key_content": os.environ["OCI_KEY"],
        }
        oci.config.validate_config(config)
        compartment_id = config["tenancy"]
        options = {"retry_strategy": oci.retry.NoneRetryStrategy(), "timeout": (10, 60)}
        compute = oci.core.ComputeClient(config, **options)

        for instance in compute.list_instances(compartment_id=compartment_id).data:
            if instance.display_name == INSTANCE_NAME and instance.lifecycle_state not in ("TERMINATED", "TERMINATING"):
                log(f"서버 생성 성공: {instance.display_name} ({instance.lifecycle_state}, {instance.shape})")
                return "found"

        network = oci.core.VirtualNetworkClient(config, **options)
        subnets = [s for s in network.list_subnets(compartment_id=compartment_id).data
                   if not s.prohibit_public_ip_on_vnic and s.lifecycle_state == "AVAILABLE"]
        if not subnets:
            log("오류: 공용 서브넷을 찾지 못함")
            return "retry"

        availability_domain = oci.identity.IdentityClient(config, **options).list_availability_domains(compartment_id).data[0].name
        images = compute.list_images(compartment_id, operating_system="Canonical Ubuntu",
                                     operating_system_version="24.04", shape="VM.Standard.A1.Flex",
                                     sort_by="TIMECREATED").data
        if not images:
            log("오류: Ubuntu 24.04 ARM 이미지를 찾지 못함")
            return "retry"

        details = oci.core.models.LaunchInstanceDetails(
            compartment_id=compartment_id, availability_domain=availability_domain,
            display_name=INSTANCE_NAME, shape="VM.Standard.A1.Flex",
            shape_config=oci.core.models.LaunchInstanceShapeConfigDetails(ocpus=OCPU, memory_in_gbs=MEMORY_GB),
            source_details=oci.core.models.InstanceSourceViaImageDetails(image_id=images[0].id),
            create_vnic_details=oci.core.models.CreateVnicDetails(subnet_id=subnets[0].id, assign_public_ip=True),
            metadata={"ssh_authorized_keys": os.environ["SSH_PUB"].strip()},
        )
        instance = compute.launch_instance(details).data
        log(f"생성 요청 성공: {OCPU} OCPU/{MEMORY_GB}GB ({instance.lifecycle_state}) - 다음 시도에서 확인")
        return "retry"
    except Exception as error:
        if type(error).__name__ == "ServiceError":
            handle_service_error(error)
        elif type(error).__name__ in ("InvalidConfig", "InvalidKeyFilePath", "InvalidPrivateKey"):
            stop_with(f"설정 오류({type(error).__name__}): {error}")
        else:
            log(safe_message(f"오류({type(error).__name__}): {error}"))
        return "stop" if STOP_REASON else "retry"


def main():
    for name in REQUIRED_ENV:
        if name in os.environ:
            os.environ[name] = os.environ[name].lstrip("\ufeff").strip() + ("\n" if name == "OCI_KEY" else "")
    missing = [name for name in REQUIRED_ENV if not os.environ.get(name)]
    if missing:
        log("환경 변수 누락: " + ", ".join(missing))
        return 1

    try:
        loop_minutes = max(0, int(os.environ.get("LOOP_MINUTES", "0")))
    except ValueError:
        loop_minutes = 0
    started = time.monotonic()
    deadline = started + loop_minutes * 60
    while True:
        result = attempt()
        if result in ("found", "stop"):
            break
        remaining = deadline - time.monotonic()
        if loop_minutes == 0 or remaining < 600:
            break
        log("다음 시도까지 10분 대기")
        time.sleep(600)

    output_file = os.environ.get("GITHUB_OUTPUT")
    if output_file:
        with open(output_file, "a", encoding="utf-8") as output:
            output.write(f"found={'true' if result == 'found' else 'false'}\n")
            output.write(f"stop={'true' if result == 'stop' else 'false'}\n")
            if result == "stop":
                output.write(f"stop_reason={STOP_REASON}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
