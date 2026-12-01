# KEYS: session, active index, issuance counter, optional idempotency key.
# ARGV: session ID, owner, purpose, code, TTL, issue limit, window TTL,
# request fingerprint, registration pending flag, session key prefix.
CREATE_OTP = """
local attempt_key = KEYS[4]
if attempt_key then
    local attempt = redis.call("HMGET", attempt_key, "fingerprint", "session_id")
    if attempt[1] then
        if attempt[1] ~= ARGV[8] then
            return {"conflict", math.ceil(redis.call("PTTL", attempt_key) / 1000)}
        end
        local session_key = ARGV[10] .. attempt[2]
        local ttl = math.max(0, math.ceil(redis.call("PTTL", session_key) / 1000))
        local pending = redis.call("HGET", session_key, "registration_pending") or "0"
        return {"existing", attempt[2], ttl, pending}
    end
end
local active_session = redis.call("GET", KEYS[2])
if active_session == ARGV[1] then
    local pending = redis.call("HGET", KEYS[1], "registration_pending") or "0"
    local ttl = math.max(0, math.ceil(redis.call("PTTL", KEYS[1]) / 1000))
    return {"existing", ARGV[1], ttl, pending}
end
if active_session then
    return {"active", math.ceil(redis.call("PTTL", KEYS[2]) / 1000)}
end
local issued = redis.call("GET", KEYS[3])
if issued and tonumber(issued) >= tonumber(ARGV[6]) then
    return {"limited", math.ceil(redis.call("PTTL", KEYS[3]) / 1000)}
end
if redis.call("EXISTS", KEYS[1]) == 1 then
    return {"collision"}
end

if issued then
    redis.call("INCR", KEYS[3])
else
    redis.call("SET", KEYS[3], 1, "EX", ARGV[7])
end
redis.call("HSET", KEYS[1],
    "owner", ARGV[2], "purpose", ARGV[3], "code", ARGV[4], "attempts", 0,
    "registration_pending", ARGV[9])
redis.call("EXPIRE", KEYS[1], ARGV[5])
redis.call("SET", KEYS[2], ARGV[1], "EX", ARGV[5])
if attempt_key then
    redis.call("HSET", attempt_key, "fingerprint", ARGV[8], "session_id", ARGV[1])
    redis.call("EXPIRE", attempt_key, ARGV[5])
end
return {"created", ARGV[1], tonumber(ARGV[5]), ARGV[9]}
"""

# KEYS: session, active index.
# ARGV: session ID, owner, expected purpose, submitted code, attempt limit.
VERIFY_OTP = """
local session = redis.call("HMGET", KEYS[1], "owner", "purpose", "code", "registration_pending")
if session[1] ~= ARGV[2] or session[2] ~= ARGV[3]
    or session[4] == "1"
    or redis.call("GET", KEYS[2]) ~= ARGV[1] then
    return "expired"
end

if session[3] == ARGV[4] then
    redis.call("DEL", KEYS[1], KEYS[2])
    return "verified"
end

if redis.call("HINCRBY", KEYS[1], "attempts", 1) >= tonumber(ARGV[5]) then
    redis.call("DEL", KEYS[1], KEYS[2])
    return "limited"
end
return "invalid"
"""

# KEYS: session, active index, optional idempotency key. ARGV: session ID.
CANCEL_OTP = """
if redis.call("GET", KEYS[2]) == ARGV[1] then
    redis.call("DEL", KEYS[1], KEYS[2])
    if KEYS[3] and redis.call("HGET", KEYS[3], "session_id") == ARGV[1] then
        redis.call("DEL", KEYS[3])
    end
end
"""

REGISTRATION_READY = """
if redis.call("GET", KEYS[2]) == ARGV[1] and redis.call("EXISTS", KEYS[1]) == 1 then
    redis.call("HDEL", KEYS[1], "registration_pending")
    return 1
end
return 0
"""

# KEYS: session, publication lease. ARGV: action, lease token, lease seconds.
PUBLISH_OTP = """
if ARGV[1] == "claim" then
    local ttl = math.max(0, math.ceil(redis.call("PTTL", KEYS[1]) / 1000))
    if ttl == 0 or redis.call("HGET", KEYS[1], "queued") == "1" then
        return {"done", ttl}
    end
    if redis.call("HGET", KEYS[1], "registration_pending") ~= "1" then
        if redis.call("GET", KEYS[2]) == ARGV[2]
            or redis.call("SET", KEYS[2], ARGV[2], "EX", ARGV[3], "NX") then
            return {"claimed", ttl}
        end
    end
    return {"pending", 1}
end
if redis.call("GET", KEYS[2]) == ARGV[2] then
    if ARGV[1] == "complete" and redis.call("EXISTS", KEYS[1]) == 1 then
        redis.call("HSET", KEYS[1], "queued", "1")
    end
    redis.call("DEL", KEYS[2])
end
return {"done", math.max(0, math.ceil(redis.call("PTTL", KEYS[1]) / 1000))}
"""
