# KEYS[1] is the user index. Legacy members are JTIs with a separate key layout.
# New members are stable session IDs, distinguished by the "session:" prefix.
_SESSION_INDEX = """
local index = KEYS[1]

local function session_key(member)
    if string.sub(member, 1, 8) == "session:" then
        return index .. ":" .. member
    end
    return "refresh:" .. member
end

local function remove_session(member)
    redis.call("DEL", session_key(member))
    redis.call("ZREM", index, member)
end

local function save_session(member, jti, ttl)
    local now = redis.call("TIME")
    local activity = string.format("%s.%06d", now[1], tonumber(now[2]))
    redis.call("SET", session_key(member), jti, "EX", ttl)
    redis.call("ZADD", index, activity, member)
    if redis.call("PTTL", index) < tonumber(ttl) * 1000 then
        redis.call("EXPIRE", index, ttl)
    end
end
"""

# ARGV: session ID, JTI, TTL, session limit.
CREATE_REFRESH_SESSION = _SESSION_INDEX + """
local member = "session:" .. ARGV[1]
local limit = tonumber(ARGV[4])
if limit < 1 or tonumber(ARGV[3]) < 1 then
    return 0
end
local current_jti = redis.call("GET", session_key(member))
if current_jti then
    -- Redis clients can retry the same command after a lost Redis reply.
    if current_jti == ARGV[2] and redis.call("ZSCORE", index, member) then
        return 1
    end
    return 0
end

for _, existing in ipairs(redis.call("ZRANGE", index, 0, -1)) do
    if redis.call("EXISTS", session_key(existing)) == 0 then
        redis.call("ZREM", index, existing)
    end
end

local excess = redis.call("ZCARD", index) - limit + 1
if excess > 0 then
    for _, oldest in ipairs(redis.call("ZRANGE", index, 0, excess - 1)) do
        remove_session(oldest)
    end
end

save_session(member, ARGV[2], ARGV[3])
return 1
"""

# ARGV: user ID, session ID (legacy fallback: JTI), presented JTI, legacy flag.
_CURRENT_SESSION = _SESSION_INDEX + """
local member = "session:" .. ARGV[2]
local presented_jti = ARGV[3]

local function active_session()
    if redis.call("ZSCORE", index, member) then
        local jti = redis.call("GET", session_key(member))
        if jti then
            return member, jti
        end
    end

    if ARGV[4] == "1"
        and redis.call("ZSCORE", index, presented_jti)
        and redis.call("GET", session_key(presented_jti)) == ARGV[1] then
        return presented_jti, presented_jti
    end
end

local active_member, active_jti = active_session()
"""

# ARGV continues with the new JTI and TTL.
ROTATE_REFRESH_SESSION = _CURRENT_SESSION + """
local new_jti = ARGV[5]
local ttl = ARGV[6]
if not active_member or new_jti == presented_jti or tonumber(ttl) < 1 then
    return 0
end
-- The same Redis command can be retried with its original successor JTI.
-- A separate refresh request generates a different successor JTI.
if active_member == member and active_jti == new_jti then
    return 1
end
if active_jti ~= presented_jti then
    remove_session(active_member)
    return 2
end

save_session(member, new_jti, ttl)
if active_member ~= member then
    remove_session(active_member)
end
return 1
"""

REVOKE_REFRESH_SESSION = _CURRENT_SESSION + """
if active_member then
    remove_session(active_member)
end
"""

REVOKE_ALL_REFRESH_SESSIONS = _CURRENT_SESSION + """
if not active_member or active_jti ~= presented_jti then
    return 0
end

for _, existing in ipairs(redis.call("ZRANGE", index, 0, -1)) do
    redis.call("DEL", session_key(existing))
end
redis.call("DEL", index)
return 1
"""
