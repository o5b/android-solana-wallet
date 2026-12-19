import logging
from typing import List, Union, Tuple, Dict, Any, Literal
import httpx
import base58
import asyncio
import time

from solana.keypair import Keypair
from solana.diagnostics import submission_failure
from solana.publickey import PublicKey
from solana.transaction import Transaction
from solana.system_program import TransferParams, transfer
from solana.commitment import COMMITMENT_RANKS, Commitment, Confirmed

log = logging.getLogger(__name__)


async def get_blockhash(network):
    blockhash = None
    url = network
    headers = {"Content-Type": "application/json"}
    payload = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "getLatestBlockhash",
        "params": [{"commitment": "finalized"}]
    }
    async with httpx.AsyncClient() as client:
        response = await client.post(url, headers=headers, json=payload)

    log.debug("Blockhash response received")

    if response.status_code == 200:
        blockhash = response.json().get("result", {}).get("value", {}).get('blockhash', '')

    return blockhash

async def confirm_transaction(tx_sig: str, network: str, commitment: Commitment = Confirmed, sleep_seconds: float = 0.5, timeout_seconds: float = 60) -> Dict:
    base58_sig = ''
    if isinstance(tx_sig, str):
        base58_sig = base58.b58encode(base58.b58decode(tx_sig.encode("ascii"))).decode("utf-8")
    else:
        base58_sig = base58.b58encode(tx_sig).decode("utf-8")

    url = network
    headers = {"Content-Type": "application/json"}
    payload = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "getSignatureStatuses",
        "params": [
            [base58_sig],
            {"searchTransactionHistory": False}
        ]
    }

    deadline = time.time() + timeout_seconds
    max_429_retries = 10
    retry_429_count = 0
    last_resp = None
    last_seen_status = None

    async with httpx.AsyncClient() as client:
        while time.time() < deadline:
            try:
                response = await client.post(url, headers=headers, json=payload)
            except httpx.HTTPError:
                log.debug("Confirmation network failure, retrying")
                await asyncio.sleep(min(sleep_seconds * 4, 5))
                continue

            # Public RPC rate-limit: back off and retry instead of failing.
            if response.status_code == 429:
                retry_429_count += 1
                if retry_429_count > max_429_retries:
                    raise Exception("Rate limited while confirming transaction")
                retry_after = float(response.headers.get("retry-after") or min(2 ** retry_429_count, 20))
                log.debug("Confirmation HTTP 429, retrying")
                await asyncio.sleep(retry_after)
                continue

            resp = response.json()
            maybe_rpc_error = resp.get("error")
            if maybe_rpc_error is not None:
                # JSON-RPC 429 is the same rate-limit encoded at the protocol level.
                err_code = maybe_rpc_error.get("code") if isinstance(maybe_rpc_error, dict) else None
                if err_code == 429:
                    retry_429_count += 1
                    if retry_429_count > max_429_retries:
                        raise Exception("Confirmation RPC rate limited")
                    backoff = min(2 ** retry_429_count, 20)
                    log.debug("Confirmation RPC rate limited, retrying")
                    await asyncio.sleep(backoff)
                    continue
                raise Exception("Confirmation RPC failed")

            last_resp = resp
            resp_value = resp["result"]["value"][0]
            if resp_value is not None:
                confirmation_status = resp_value.get("confirmationStatus")
                last_seen_status = confirmation_status
                if confirmation_status is not None:
                    if confirmation_status not in COMMITMENT_RANKS:
                        raise ValueError("Unexpected RPC confirmation status")
                    confirmation_rank = COMMITMENT_RANKS[confirmation_status]
                    commitment_rank = COMMITMENT_RANKS[commitment]
                    if confirmation_rank >= commitment_rank:
                        log.debug("Confirmation commitment reached")
                        break
            await asyncio.sleep(sleep_seconds)
        else:
            # Timed out. The transaction may still have been accepted by the
            # cluster (any status observed): return the last response instead
            # of raising so the caller knows the tx was at least submitted.
            # Only raise if we never observed the transaction at all.
            if last_resp is not None and last_seen_status is not None:
                log.warning("Confirmation timed out after submission")
                return last_resp
            raise Exception("Unable to confirm transaction")

    return last_resp if last_resp is not None else resp

async def transfer_sol_token(
    sender_address: str,
    sender_private_key: str,
    recipient_address: str,
    amount: float,
    network: str,
    priority_fee: int | None = None,
    cu_limit: int = 2000,
) -> dict:
    try:
        sender_kp = Keypair.from_seed(bytes.fromhex(sender_private_key))

        txn = Transaction()
        txn.recent_blockhash = await get_blockhash(network)
        txn.fee_payer = PublicKey(sender_address)

        # Optional priority fee (ComputeBudget): emit limit + price first.
        from solana.compute_budget import priority_fee_instructions
        txn.add(*priority_fee_instructions(priority_fee, cu_limit))

        txn.add(
            transfer(
                TransferParams(
                    from_pubkey=PublicKey(sender_address),
                    to_pubkey=PublicKey(recipient_address),
                    lamports=int(float(amount) * 1_000_000_000),
                )
            )
        )
        txn.sign(sender_kp)

        url = network
        headers = {"Content-Type": "application/json"}
        payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "sendTransaction",
            "params": [base58.b58encode(txn.serialize()).decode("utf-8")]
        }
        log.debug("Submitting SOL transfer")

        async with httpx.AsyncClient() as client:
            response = await client.post(url, headers=headers, json=payload)

        if response.status_code == 200:
            response_json = response.json()
            if 'result' in response_json:
                resp_confirm_transaction = await confirm_transaction(tx_sig=response_json['result'], network=network)
                return resp_confirm_transaction
            return submission_failure(response_json)
        return {'error': f'Response status code: {response.status_code}'}

    except Exception:
        log.warning("SOL transfer failed")
        return {"error": "SOL transfer failed"}

async def get_min_sol_balance(network: str) -> float | None:
    url = network
    headers = {"Content-Type": "application/json"}
    payload = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "getMinimumBalanceForRentExemption",
        "params": [50]
    }
    try:
        async with httpx.AsyncClient() as client:
            for attempt in range(5):
                try:
                    response = await client.post(url, headers=headers, json=payload)
                    if response.status_code == 200:
                        response_data = response.json()
                        maybe_rpc_error = response_data.get("error")
                        if maybe_rpc_error is not None:
                            log.warning("Rent exemption RPC error")
                            continue
                        if 'result' in response_data:
                            min_sol_balance = response_data.get('result')
                            return float(min_sol_balance) / 1_000_000_000
                except Exception:
                    log.debug("Rent exemption lookup failed, retrying")
                    await asyncio.sleep(10)
            else:
                log.warning("Rent exemption retries exhausted")
                return None
    except Exception:
        log.warning("Rent exemption lookup failed")
        return None
