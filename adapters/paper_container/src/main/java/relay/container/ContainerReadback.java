package relay.container;

import java.nio.ByteBuffer;
import java.util.ArrayList;
import java.util.List;
import java.util.Optional;
import java.util.Set;
import java.util.UUID;
import net.minecraft.core.BlockPos;
import net.minecraft.world.item.Item;
import net.minecraft.world.item.crafting.RecipeType;
import net.minecraft.world.item.crafting.SingleRecipeInput;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.world.entity.npc.AbstractVillager;
import net.minecraft.world.inventory.AbstractContainerMenu;
import net.minecraft.world.inventory.ChestMenu;
import net.minecraft.world.inventory.FurnaceMenu;
import net.minecraft.world.level.block.entity.FurnaceBlockEntity;
import org.bukkit.craftbukkit.inventory.CraftInventory;
import net.minecraft.world.inventory.CraftingMenu;
import net.minecraft.world.inventory.MerchantMenu;
import net.minecraft.world.level.block.Blocks;
import net.minecraft.world.level.block.entity.ChestBlockEntity;
import org.bukkit.GameMode;
import org.bukkit.NamespacedKey;
import org.bukkit.persistence.PersistentDataType;
import org.bukkit.event.block.BlockPlaceEvent;
import org.bukkit.craftbukkit.entity.CraftPlayer;
import org.bukkit.craftbukkit.inventory.CraftInventoryMerchant;
import org.bukkit.craftbukkit.inventory.CraftMerchant;
import org.bukkit.entity.Player;
import org.bukkit.event.EventHandler;
import org.bukkit.event.EventPriority;
import org.bukkit.event.Listener;
import org.bukkit.event.entity.PlayerDeathEvent;
import org.bukkit.event.inventory.InventoryCloseEvent;
import org.bukkit.event.inventory.InventoryOpenEvent;
import org.bukkit.event.player.PlayerQuitEvent;
import org.bukkit.event.player.PlayerRespawnEvent;
import org.bukkit.event.player.PlayerChangedWorldEvent;
import org.bukkit.plugin.java.JavaPlugin;
import org.bukkit.plugin.messaging.PluginMessageListener;

/** Pinned Paper 1.21.8 build60 read-only current menu. Explicit own actor only. */
public final class ContainerReadback extends JavaPlugin implements Listener, PluginMessageListener {
    static final String CHANNEL="relay:menu_v1", EXTENDED="relay:menu_v2";
    private UUID individual;
    private NamespacedKey placementKey;
    private boolean stashProvenance;
    private Player connection;
    private AbstractContainerMenu previous, proven, closed;
    private long generation, closedGeneration;
    private int lastTicket;
    private long lastTick=-1;

    @Override public void onEnable() {
        try {
            if (!getServer().getIp().equals("127.0.0.1") || getServer().getPort()==25565
                    || !getServer().getMinecraftVersion().equals("1.21.8")
                    || !(getConfig().getKeys(false).equals(Set.of("player")) ||
                       getConfig().getKeys(false).equals(Set.of("player","stash_provenance")) &&
                       getConfig().isBoolean("stash_provenance"))) throw new IllegalArgumentException();
            var player=getConfig().getString("player","");
            individual=UUID.fromString(player);
            if (!individual.toString().equals(player)) throw new IllegalArgumentException();
        } catch (IllegalArgumentException e) {
            getLogger().warning("Menu readback disabled: expected isolated Paper and explicit UUID");
            getServer().getPluginManager().disablePlugin(this); return;
        }
        stashProvenance=getConfig().getBoolean("stash_provenance",false);
        placementKey=new NamespacedKey(this,"observed_chest_placement");
        var messenger=getServer().getMessenger();
        messenger.registerIncomingPluginChannel(this,CHANNEL,this);
        messenger.registerOutgoingPluginChannel(this,CHANNEL);
        messenger.registerIncomingPluginChannel(this,EXTENDED,this);
        messenger.registerOutgoingPluginChannel(this,EXTENDED);
        getServer().getPluginManager().registerEvents(this,this);
    }
    private boolean subject(Player player) {
        return player.getUniqueId().equals(individual) && getServer().getPlayer(individual)==player;
    }
    private void retire(Player player) {
        if (connection==player) previous=proven=closed=null; // retire all former menu scope
    }
    @EventHandler(priority=EventPriority.MONITOR, ignoreCancelled=true)
    public void open(InventoryOpenEvent event) {
        if (event.getPlayer() instanceof Player p && subject(p)) retire(p);
    }
    @EventHandler(priority=EventPriority.MONITOR)
    public void close(InventoryCloseEvent event) {
        if (event.getPlayer() instanceof Player p && subject(p) && connection==p) {
            // Listen to actual server close for the last independently proven menu,
            // not a client's locally emitted close event. Read later verifies inventory menu.
            closed=proven!=null && previous==proven && event.getView()==proven.getBukkitView()?proven:null;
            closedGeneration=generation;
            previous=proven=null;
        }
    }
    @EventHandler public void death(PlayerDeathEvent event) { retire(event.getEntity()); }
    @EventHandler public void respawn(PlayerRespawnEvent event) { retire(event.getPlayer()); }
    @EventHandler public void change(PlayerChangedWorldEvent event) { retire(event.getPlayer()); }
    @EventHandler public void quit(PlayerQuitEvent event) {
        if(connection==event.getPlayer()){ previous=proven=closed=null; connection=null; }
    }

    // An actual isolated actor BlockPlaceEvent creates durable observation
    // metadata only, never changes contents or grants access to this chest.
    // Every placement (including another actor) clears copied metadata.
    private String placementPrefix(Player p, BlockPos pos) {
        return Receipt.placementKey(p.getUniqueId(),p.getWorld().getUID(),pos.getX(),pos.getY(),pos.getZ());
    }
    @EventHandler(priority=EventPriority.MONITOR, ignoreCancelled=true)
    public void placed(BlockPlaceEvent event) {
        var player=event.getPlayer();
        var block=event.getBlockPlaced();
        if(!stashProvenance || !(player instanceof CraftPlayer cp) || !getServer().isPrimaryThread()
                || !block.getWorld().equals(player.getWorld())) return;
        var level=cp.getHandle().level();
        var pos=new BlockPos(block.getX(),block.getY(),block.getZ());
        if(!level.hasChunkAt(pos) || !(level.getBlockEntity(pos) instanceof ChestBlockEntity chest)) return;
        var data=chest.persistentDataContainer;
        data.remove(placementKey);
        var state=level.getBlockStateIfLoaded(pos);
        if(subject(player) && player.getGameMode()==GameMode.SURVIVAL
                && state!=null && state.is(Blocks.CHEST)
                && state.getValue(net.minecraft.world.level.block.ChestBlock.TYPE)==net.minecraft.world.level.block.state.properties.ChestType.SINGLE)
            data.set(placementKey,PersistentDataType.STRING,placementPrefix(player,pos)+UUID.randomUUID());
        chest.setChanged();
    }
    private UUID observedPlacement(Player player, AbstractContainerMenu menu) {
        if(!stashProvenance || !(menu instanceof ChestMenu cm) || !(cm.getContainer() instanceof ChestBlockEntity chest)
                || !(player instanceof CraftPlayer cp)) return null;
        var level=cp.getHandle().level();
        var pos=chest.getBlockPos();
        if(chest.getLevel()!=level || !level.hasChunkAt(pos) || level.getBlockEntity(pos)!=chest) return null;
        var state=level.getBlockStateIfLoaded(pos);
        if(state==null || !state.is(Blocks.CHEST)
                || state.getValue(net.minecraft.world.level.block.ChestBlock.TYPE)!=net.minecraft.world.level.block.state.properties.ChestType.SINGLE) return null;
        var stored=chest.persistentDataContainer.get(placementKey,PersistentDataType.STRING);
        return Receipt.matchPlacement(stored,player.getUniqueId(),player.getWorld().getUID(),pos.getX(),pos.getY(),pos.getZ());
    }

    private Receipt.Source block(int kind,String level,BlockPos pos) {
        return Receipt.Source.block(kind,level,pos.getX(),pos.getY(),pos.getZ());
    }
    private boolean near(ServerPlayer actor, BlockPos pos) {
        return actor.distanceToSqr(pos.getX()+0.5, pos.getY()+0.5, pos.getZ()+0.5)<=64;
    }
    private Receipt.Source source(ServerPlayer actor, AbstractContainerMenu menu, String world) {
        var level=actor.level();
        if(menu instanceof ChestMenu chest && chest.getContainer() instanceof ChestBlockEntity actual) {
            var pos=actual.getBlockPos();
            // A generic/custom or double chest is not a physical single chest proof.
            if(actual.getLevel()!=level || !near(actor,pos) || !level.hasChunkAt(pos)
                    || level.getBlockEntity(pos)!=actual) return null;
            var state=level.getBlockStateIfLoaded(pos);
            if(state==null || !(state.is(Blocks.CHEST)||state.is(Blocks.TRAPPED_CHEST))) return null;
            return block(Receipt.CHEST,world,pos);
        }
        if(menu instanceof FurnaceMenu && menu.getBukkitView().getTopInventory() instanceof CraftInventory contents
                && contents.getInventory() instanceof FurnaceBlockEntity actual) {
            var pos=actual.getBlockPos();
            if(actual.getLevel()!=level || !near(actor,pos) || !level.hasChunkAt(pos)
                    || level.getBlockEntity(pos)!=actual) return null;
            var state=level.getBlockStateIfLoaded(pos);
            if(state==null || !state.is(Blocks.FURNACE)) return null;
            return block(Receipt.FURNACE,world,pos);
        }
        if(menu instanceof CraftingMenu craft) {
            // Vanilla derives this access from the clicked table. EMPTY access has no holder.
            return craft.access.evaluate((targetLevel,pos) -> {
                if(targetLevel!=level || !near(actor,pos) || !level.hasChunkAt(pos)) return Optional.<Receipt.Source>empty();
                var state=level.getBlockStateIfLoaded(pos);
                return state!=null && state.is(Blocks.CRAFTING_TABLE)
                    ? Optional.of(block(Receipt.TABLE,world,pos)) : Optional.<Receipt.Source>empty();
            }).flatMap(x->x).orElse(null);
        }
        if(menu instanceof MerchantMenu && menu.getBukkitView().getTopInventory() instanceof CraftInventoryMerchant contents
                && contents.getMerchant() instanceof CraftMerchant craft
                && craft.getMerchant() instanceof AbstractVillager actual
                && actual.level()==level && actual.isAlive() && actor.distanceToSqr(actual)<=64
                && actual.getTradingPlayer()==actor) {
            return Receipt.Source.merchant(world,actual.getId(),actual.getUUID());
        }
        return null;
    }

    private static Receipt.Item item(net.minecraft.world.item.ItemStack item) {
        return item.isEmpty() ? new Receipt.Item(-1,0,true) :
             new Receipt.Item(Item.getId(item.getItem()),item.getCount(),item.getComponentsPatch().isEmpty());
    }
    @Override public void onPluginMessageReceived(String channel, Player player, byte[] message) {
        if((!CHANNEL.equals(channel)&&!EXTENDED.equals(channel))||message.length!=8||!getServer().isPrimaryThread()
            ||!subject(player)||player.isDead()||player.getHealth()<=0||player.getGameMode()!=GameMode.SURVIVAL
            ||!(player instanceof CraftPlayer craftPlayer)) return;
        if(connection!=player) { connection=player; previous=proven=closed=null; lastTicket=0; lastTick=-1; }
        var request=ByteBuffer.wrap(message);
        int ticket=request.getInt(), clientMenu=request.getInt();
        long tick=Integer.toUnsignedLong(getServer().getCurrentTick());
        if(Integer.compareUnsigned(ticket,lastTicket)<=0 || tick==lastTick) return;
        lastTicket=ticket; lastTick=tick;
        ServerPlayer actor=craftPlayer.getHandle();
        AbstractContainerMenu menu=actor.containerMenu;
        // After a server-confirmed closure, ask the server whether its actual menu
        // returned to inventory. No source selected or window opened by this query.
        if(clientMenu==0) {
            if(menu==actor.inventoryMenu && closed!=null && closedGeneration>0)
                player.sendPluginMessage(this,channel,
                    Receipt.closed(ticket,player.getEntityId(),individual,closed.containerId,closedGeneration));
            return;
        }
        if(menu==actor.inventoryMenu || menu.containerId<=0 || menu.containerId!=clientMenu
                || player.getOpenInventory()!=menu.getBukkitView() || !menu.checkReachable) return;
        // Validate known loaded same-world physical source before vanilla stillValid
        // (its implementation can call getBlockState/getBlockEntity).
        var src=source(actor,menu,player.getWorld().getKey().toString());
        if(src==null || menu.slots.size()!=Receipt.slots(src.kind()) || !menu.stillValid(actor)) return;
        if(menu!=previous) {
            if(generation==Long.MAX_VALUE) return;
            ++generation; previous=menu; proven=closed=null;
        }
        List<Receipt.Item> slots=new ArrayList<>();
        for(var slot:menu.slots) slots.add(item(slot.getItem()));
        // Adjusted actual costA (not base price), optional second cost and current stock.
        int totalQuotes=0; List<Receipt.Quote> quotes=new ArrayList<>();
        if(menu instanceof MerchantMenu trade) {
            var available=trade.getOffers();
            totalQuotes=available.size();
            for(int i=0;i<Math.min(totalQuotes,16);i++) {
                var quote=available.get(i);
                quotes.add(new Receipt.Quote(i,item(quote.getCostA()),item(quote.getCostB()),
                    item(quote.getResult()),quote.getUses(),quote.isOutOfStock()));
            }
        }
        // Furnace roles are the server's exact current Slot.mayPlace verdict for
        // each actual carried slot, not a guessed list of ores or fuels.
        byte[] roles=null;
        if(src.kind()==Receipt.FURNACE) {
            if(!EXTENDED.equals(channel)) return;
            var roleBuffer=ByteBuffer.allocate(36*9);
            for(int i=3;i<39;i++) {
                var stack=menu.slots.get(i).getItem();
                // Input accepts some items with no cooking recipe; require actual
                // current server smelting recipe and ordinary plain result as well.
                int bits=0, resultId=-1, resultCount=0;
                if(!stack.isEmpty()) {
                    if(menu.slots.get(1).mayPlace(stack)) bits|=2;
                    if(menu.slots.get(0).mayPlace(stack)) {
                        var input=new SingleRecipeInput(stack.copyWithCount(1));
                        var recipe=actor.level().recipeAccess().getRecipeFor(RecipeType.SMELTING,input,actor.level());
                        if(recipe.isPresent()) {
                            var output=recipe.get().value().assemble(input,actor.level().registryAccess());
                            if(!output.isEmpty() && output.getCount()<=64 && output.getComponentsPatch().isEmpty()) {
                                bits|=1; resultId=Item.getId(output.getItem()); resultCount=output.getCount();
                            }
                        }
                    }
                }
                roleBuffer.put((byte)bits).putInt(resultId).putInt(resultCount);
            }
            roles=roleBuffer.array();
        }
        // No block load, mutation, menu opening, click or external listener occurs.
        try {
            byte[] response=EXTENDED.equals(channel)
                ? Receipt.encodeExtended(ticket,player.getEntityId(),individual,menu.containerId,
                  generation,menu.getStateId(),src,item(menu.getCarried()),slots,totalQuotes,quotes,roles)
                : Receipt.encode(ticket,player.getEntityId(),individual,menu.containerId,
                  generation,menu.getStateId(),src,menu.getCarried().isEmpty(),slots,totalQuotes,quotes);
            if(EXTENDED.equals(channel) && src.kind()==Receipt.CHEST) {
                var marker=observedPlacement(player,menu);
                if(marker!=null) response=Receipt.placement(response,player.getWorld().getUID(),marker);
            }
            player.sendPluginMessage(this,channel,response); proven=menu;
        } catch(IllegalArgumentException ex) { /* unsupported state: no proof */ }
    }
}
