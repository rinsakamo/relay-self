package relay.c1;

import java.nio.ByteBuffer;
import java.util.List;
import java.util.Set;
import java.util.UUID;
import org.bukkit.GameMode;
import org.bukkit.Location;
import org.bukkit.Material;
import org.bukkit.World;
import org.bukkit.entity.Player;
import org.bukkit.event.EventHandler;
import org.bukkit.event.EventPriority;
import org.bukkit.event.Listener;
import org.bukkit.event.entity.PlayerDeathEvent;
import org.bukkit.event.player.PlayerChangedWorldEvent;
import org.bukkit.event.player.PlayerMoveEvent;
import org.bukkit.event.player.PlayerQuitEvent;
import org.bukkit.event.player.PlayerRespawnEvent;
import org.bukkit.event.player.PlayerTeleportEvent;
import org.bukkit.plugin.java.JavaPlugin;
import org.bukkit.plugin.messaging.PluginMessageListener;

/** Own-actor readback of one explicitly prepared, visited pad in an isolated Paper world. */
public final class HomeReadback extends JavaPlugin implements Listener, PluginMessageListener {
    static final String CHANNEL = "relay:home_v1";
    private UUID individual;
    private String level;
    private int x, y, z;
    private Player visitor, connection;
    private World visitedWorld;
    private final Visit visit = new Visit();
    private long lastTick = -5;
    private int lastTicket;

    @Override
    public void onEnable() {
        // No listening socket, commands, writes, relocation, privileges or automatic installation.
        try {
            configure();
        } catch (IllegalArgumentException ex) {
            getLogger().warning("C1 home readback disabled: expected isolated Paper and one explicit pad");
            getServer().getPluginManager().disablePlugin(this);
            return;
        }
        var messenger = getServer().getMessenger();
        messenger.registerIncomingPluginChannel(this, CHANNEL, this);
        messenger.registerOutgoingPluginChannel(this, CHANNEL);
        getServer().getPluginManager().registerEvents(this, this);
    }

    private void configure() {
        var conf = getConfig();
        if (!getServer().getIp().equals("127.0.0.1") || getServer().getPort() == 25565
                || !getServer().getMinecraftVersion().equals("1.21.8")
                || !conf.getKeys(false).equals(Set.of("player", "level", "feet"))) {
            throw new IllegalArgumentException();
        }
        String player = conf.getString("player", "");
        individual = UUID.fromString(player);
        level = conf.getString("level", "");
        List<?> cells = conf.getList("feet", List.of());
        if (!individual.toString().equals(player) || !level.matches("[a-z0-9_.-]+:[a-z0-9_./-]+")
                || cells.size() != 3 || !(cells.get(0) instanceof Integer xx)
                || !(cells.get(1) instanceof Integer yy) || !(cells.get(2) instanceof Integer zz)
                || Math.abs((long) xx) > 29_999_980 || Math.abs((long) zz) > 29_999_980
                || Math.abs((long) yy) > 2048) {
            throw new IllegalArgumentException();
        }
        x = xx;
        y = yy;
        z = zz;
    }

    private boolean subject(Player player) {
        // This object comes from the current Paper connection, never a username lookup.
        return player.getUniqueId().equals(individual) && getServer().getPlayer(individual) == player;
    }

    private boolean at(Location p) {
        return p.getWorld().getKey().toString().equals(level)
                && p.getBlockX() == x && p.getBlockY() == y && p.getBlockZ() == z;
    }

    @EventHandler(priority = EventPriority.MONITOR, ignoreCancelled = true)
    public void move(PlayerMoveEvent event) {
        Player actor = event.getPlayer();
        if (event instanceof PlayerTeleportEvent || !subject(actor)) return;
        Location from = event.getFrom(), to = event.getTo();
        if (from.getWorld() != to.getWorld() || !at(to)) {
            retire(actor);
        } else if (!at(from) && from.getBlockY() == y
                && Math.abs((long) from.getBlockX() - x)
                   + Math.abs((long) from.getBlockZ() - z) == 1) {
            visitor = actor;
            visitedWorld = to.getWorld();
            visit.enter();
        }
    }

    private void retire(Player player) {
        if (visitor == player) {
            visitor = null;
            visitedWorld = null;
            visit.clear();
        }
    }

    @EventHandler(priority = EventPriority.MONITOR, ignoreCancelled = true)
    public void teleport(PlayerTeleportEvent event) { retire(event.getPlayer()); }
    @EventHandler public void death(PlayerDeathEvent event) { retire(event.getEntity()); }
    @EventHandler public void respawn(PlayerRespawnEvent event) { retire(event.getPlayer()); }
    @EventHandler public void changeWorld(PlayerChangedWorldEvent event) { retire(event.getPlayer()); }
    @EventHandler
    public void quit(PlayerQuitEvent event) {
        Player player = event.getPlayer();
        retire(player);
        if (connection == player) connection = null;
    }

    private boolean stillUsable(Player player, Location p) {
        World world = p.getWorld();
        // No lookup or loading of any other column. This bounds the claim to this
        // standing pad and these geometry facts, not a route or general safety.
        if (!at(p) || Math.abs(p.getY() - y) > 0.001
                || player.isDead() || player.getHealth() <= 0 || player.isInsideVehicle()
                || player.isSleeping() || player.isFlying() || !player.isOnGround()
                || player.getGameMode() != GameMode.SURVIVAL
                || y - 1 < world.getMinHeight() || y + 1 >= world.getMaxHeight()
                || !world.isChunkLoaded(x >> 4, z >> 4)
                || !world.getWorldBorder().isInside(p)) return false;
        return world.getBlockAt(x, y - 1, z).getType() == Material.OAK_PLANKS
                && air(world.getBlockAt(x, y, z).getType())
                && air(world.getBlockAt(x, y + 1, z).getType());
    }

    private static boolean air(Material material) {
        return material == Material.AIR || material == Material.CAVE_AIR;
    }

    @Override
    public void onPluginMessageReceived(String channel, Player player, byte[] message) {
        if (!CHANNEL.equals(channel) || message.length != 4 || !getServer().isPrimaryThread()
                || !subject(player)) return;
        if (connection != player) {
            connection = player;
            lastTick = -5;
            lastTicket = 0;
        }
        int ticket = ByteBuffer.wrap(message).getInt();
        long tick = Integer.toUnsignedLong(getServer().getCurrentTick());
        if (Integer.compareUnsigned(ticket, lastTicket) <= 0
                || (tick - lastTick < 5 && tick >= lastTick)) return;
        lastTicket = ticket;
        lastTick = tick;
        Location p = player.getLocation();
        boolean present = visitor == player
                && visit.read(visitedWorld == p.getWorld() && stillUsable(player, p));
        var response = ByteBuffer.allocate(37).put(message).putInt(player.getEntityId())
                .putLong(individual.getMostSignificantBits()).putLong(individual.getLeastSignificantBits())
                .putInt(p.getBlockX()).putInt(p.getBlockY()).putInt(p.getBlockZ())
                .put((byte) (present ? 1 : 0));
        player.sendPluginMessage(this, CHANNEL, response.array());
    }
}
