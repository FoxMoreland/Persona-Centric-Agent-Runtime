package team.winefox.local;

import com.github.tartaricacid.touhoulittlemaid.entity.passive.EntityMaid;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.tags.BlockTags;
import net.minecraft.tags.ItemTags;
import net.minecraft.world.entity.Entity;
import net.minecraft.world.entity.LivingEntity;
import net.minecraft.world.entity.animal.Animal;
import net.minecraft.world.entity.animal.Sheep;
import net.minecraft.world.entity.item.ItemEntity;
import net.minecraft.world.item.*;
import net.minecraft.world.level.block.*;
import net.minecraft.world.level.block.state.BlockState;
import net.neoforged.bus.api.EventPriority;
import net.neoforged.neoforge.common.NeoForge;
import net.neoforged.neoforge.event.entity.EntityJoinLevelEvent;
import net.neoforged.neoforge.event.entity.living.BabyEntitySpawnEvent;
import java.util.*;

/** Attribute only results produced in the selected maid's native action. */
public final class WorkGoods {
    private record Drop(MaidJob job, int amount){}
    private static final Set<String> FARM=Set.of("farm","melon","cocoa","sugar_cane","grass","snow");
    private final MaidWork w;
    private final Map<UUID,Drop> pickups=new LinkedHashMap<>();
    private final Map<UUID,MaidJob> parents=new HashMap<>();
    private final Map<BlockPos,BlockState> planted=new HashMap<>();
    private final Map<UUID,MaidJob> children=new HashMap<>();
    private String sampling="";
    private int before;
    private BlockState originalCrop;
    private int caught;
    private final Map<UUID,MaidJob> sprays=new HashMap<>();
    private final Set<LivingEntity> beforeFire=new HashSet<>();
    private int reservedHoney;
    private String honeyToken="";
    private boolean seated,decided;
    private BlockPos boardPos;
    private int moves;
    private boolean gomoku;
    void describe(com.google.gson.JsonObject report){
        if(gomoku)report.addProperty("moves",moves);
    }
    private int lastFeedAt;
    private int awaiting;
    private final Set<UUID> feeds=new HashSet<>();

    WorkGoods(MaidWork work){
        w=work;
        NeoForge.EVENT_BUS.addListener(EventPriority.LOWEST,this::spawned);
        NeoForge.EVENT_BUS.addListener(EventPriority.LOWEST,this::birth);
    }

    void reset(){
        sampling="";planted.clear();seated=false;decided=false;awaiting=0;feeds.clear();
        moves=0;boardPos=null;gomoku=false;
    }
    void forget(){
        reset();sprays.clear();beforeFire.clear();pickups.clear();parents.clear();children.clear();reservedHoney=0;honeyToken="";
    }

    private static WorkGoods current(EntityMaid m){
        var w=MaidWork.current(m);
        return w==null||w.overridden()||w.rescuing()?null:w.goods;
    }

    static boolean protectFood(EntityMaid m,ItemStack i){
        var w=MaidWork.forMaid(m);
        if(w==null)return false;
        if(i.is(Items.HONEY_BOTTLE)&&w.goods.reservedHoney>0)return true;
        if(!w.active())return false;
        return switch(w.order().mode()){
            case "honey"->i.is(Items.HONEY_BOTTLE);
            case "feed_animal"->m.level().getEntitiesOfClass(Animal.class,m.getBoundingBox().inflate(12),
                a->a.isFood(i)).size()>0;
            case "feed"->true;
            case "fishing"->i.is(ItemTags.FISHES);
            default->false;
        };
    }

    void reserve(int bottles){
        if(!honeyToken.equals(w.order().id())){reservedHoney=0;honeyToken=w.order().id();}
        reservedHoney+=bottles;
    }

    public static boolean crop(EntityMaid m,BlockPos pos,BlockState state){
        var g=current(m); if(g==null||!FARM.contains(g.w.order().mode()))return true;
        var w=g.w;
        if(!w.active())return false;
        return switch(w.order().result()){
            case "sow" -> false;
            case "grass" -> state.is(Blocks.SHORT_GRASS)||state.is(Blocks.TALL_GRASS)||state.is(Blocks.FERN)||state.is(Blocks.LARGE_FERN);
            case "flower" -> state.is(BlockTags.FLOWERS);
            case "pumpkin" -> state.is(Blocks.PUMPKIN);
            case "melon" -> state.is(Blocks.MELON);
            case "wheat" -> state.is(Blocks.WHEAT);
            case "carrot" -> state.is(Blocks.CARROTS);
            case "potato" -> state.is(Blocks.POTATOES);
            case "beetroot" -> state.is(Blocks.BEETROOTS);
            default -> true;
        };
    }

    public static boolean seed(EntityMaid m,ItemStack seed){
        var g=current(m); if(g==null||!FARM.contains(g.w.order().mode()))return true;
        if(!g.w.active())return false;
        return switch(g.w.order().result()){
            case "sow","any","exact" -> true;
            default -> false;
        };
    }
    public static void beginHarvest(EntityMaid m,BlockState before){
        var g=current(m);if(g==null||!g.w.active())return;
        g.sampling="farm";g.originalCrop=before;g.before=MaidField.count(m,s->true);
    }
    public static void harvested(EntityMaid m,BlockPos pos,BlockState previous){
        var g=current(m);if(g==null||!g.sampling.equals("farm"))return;
        g.sampling="";
        // Some native harvesters overwrite their BlockState argument before returning.
        BlockState original=g.originalCrop;
        g.originalCrop=null;
        if(original!=null&&!original.equals(m.level().getBlockState(pos))){
            int delta=MaidField.count(m,s->true)-g.before;
            var j=g.w.order();
            if(j.result().equals("pickup"))g.w.credit(delta,"pickup");
            else g.w.credit(1,"harvest");
        }
    }
    private static List<BlockPos> sites(EntityMaid m,BlockPos base){
        var out=new ArrayList<BlockPos>();out.add(base.above());
        if(MaidField.mode(m).equals("cocoa"))
            for(var direction:Direction.Plane.HORIZONTAL)out.add(base.above().relative(direction));
        return out;
    }
    public static void beforePlant(EntityMaid m,BlockPos p){
        var g=current(m);if(g==null)return;
        g.planted.clear();
        for(var pos:sites(m,p))g.planted.put(pos,m.level().getBlockState(pos));
    }
    public static void planted(EntityMaid m,BlockPos p){
        var g=current(m);if(g==null||g.planted.isEmpty())return;
        int n=0;
        for(var e:g.planted.entrySet()){
            BlockState state=m.level().getBlockState(e.getKey());
            if(!state.isAir()&&!state.equals(e.getValue()))n++;
        }
        g.planted.clear();
        if(g.w.order().result().equals("sow")||g.w.order().result().equals("any"))g.w.credit(n,"sow");
    }
    public static boolean aim(EntityMaid m, LivingEntity target){
        var g=current(m);if(g==null)return true;
        var j=g.w.order();
        if(!g.w.active())return false;
        if(j.mode().equals("shears")&&j.result().equals("sheep")&&!(target instanceof Sheep))return false;
        String ask=j.target();
        return ask.equals("auto")||ask.equals("here")||MaidCombat.matches(ask,target);
    }
    public static boolean eating(EntityMaid m,ItemStack stack){return protectFood(m,stack);}
    public static boolean allowFood(EntityMaid m,ItemStack s){
        var g=current(m);
        if(g==null||!g.w.order().mode().equals("feed"))return true;
        return g.w.active()&&g.feedAllowed(s);
    }
    private boolean feedAllowed(ItemStack s){
        var j=w.order();
        if(!MaidField.specified(w.maid(),s,j))return false;
        return !rare(s)||j.permission()||j.gear().equals("rare");
    }
    private static boolean rare(ItemStack s){
        return s.is(Items.GOLDEN_APPLE)||s.is(Items.ENCHANTED_GOLDEN_APPLE)||s.is(Items.MILK_BUCKET)
            ||s.is(Items.HONEY_BOTTLE)||s.hasFoil()||s.has(net.minecraft.core.component.DataComponents.CUSTOM_NAME);
    }

    String foodCheck(){
        var m=w.maid();
        if(MaidField.count(m,s->s.getFoodProperties(w.owner())!=null && feedAllowed(s))>0)return null;
        if(MaidField.count(m,s->rare(s)&&MaidField.specified(m,s,w.order()))>0&&!w.order().permission())return "approval";
        return "food";
    }

    public static boolean begin(EntityMaid m){
        var g=current(m);if(g==null)return true;
        if(!g.w.active())return false;
        var j=g.w.order();
        g.caught=0;
        g.sampling=j.mode();
        switch(j.mode()){
            case "milk"->g.before=MaidField.count(m,Items.MILK_BUCKET);
            case "feed"->g.before=MaidField.count(m,s->true);
            case "feed_animal"->{
                if(g.awaiting>0 && m.tickCount-g.lastFeedAt<180){
                    g.sampling="";return false;
                }
                g.awaiting=0;
                g.feeds.clear();
                for(var animal:m.level().getEntitiesOfClass(Animal.class,m.getBoundingBox().inflate(3)))
                    if(animal.isInLove())g.feeds.add(animal.getUUID());
            }
        }
        return true;
    }

    public static void finish(EntityMaid m){
        var g=current(m);if(g==null)return;
        var w=g.w;
        var j=w.order();
        String sampling=g.sampling;g.sampling="";
        if(!j.mode().equals(sampling))return;
        switch(sampling){
            case "milk" -> w.credit(MaidField.count(m,Items.MILK_BUCKET)-g.before,"milk");
            case "shears" -> {
                if(!j.result().equals("wool")&&!j.result().equals("pickup")&&g.caught>0)w.credit(1,"shears");
            }
            case "feed" -> {
                if(MaidField.count(m,s->true)<g.before)w.credit(1,"fed");
            }
            case "feed_animal" -> {
                for(var a:m.level().getEntitiesOfClass(Animal.class,m.getBoundingBox().inflate(3))){
                    if(a.isInLove()&&!g.feeds.contains(a.getUUID())&&aim(m,a)){
                        g.parents.put(a.getUUID(),j);g.lastFeedAt=m.tickCount;
                        if(j.result().equals("baby")){
                            if(g.parents.values().stream().filter(j::matches).count()>=2)g.awaiting=1;
                        }else w.credit(1,"fed");
                    }
                }
            }
        }
    }

    private void birth(BabyEntitySpawnEvent e){
        if(w.maid()==null||e.getChild()==null||e.isCanceled()||e.getChild().level()!=w.maid().level())return;
        MaidJob a=parents.remove(e.getParentA().getUUID()),b=parents.remove(e.getParentB().getUUID());
        if(a!=null&&a.matches(b)&&a.result().equals("baby"))children.put(e.getChild().getUUID(),a);
    }

    private void spawned(EntityJoinLevelEvent e){
        if(e.isCanceled()||e.loadedFromDisk()||w.maid()==null||!(e.getLevel() instanceof ServerLevel)||e.getLevel()!=w.maid().level())return;
        var entity=e.getEntity();
        if(entity instanceof Animal a&&a.isBaby()){
            var parent=children.remove(a.getUUID());
            if(parent!=null){awaiting=0;w.linkedCredit(parent,1,"baby","birth-"+a.getUUID());}
        }
        if(entity instanceof com.github.tartaricacid.touhoulittlemaid.entity.item.EntityExtinguishingAgent
                &&w.active()&&sampling.equals("extinguishing"))sprays.put(entity.getUUID(),w.order());
        if(!(entity instanceof ItemEntity item)||!w.active()||sampling.isEmpty())return;
        var j=w.order();
        var stack=item.getItem();
        boolean pickup=j.result().equals("pickup")||j.result().equals("wool");
        if(sampling.equals("shears")){
            if(j.result().equals("wool")&&!stack.is(ItemTags.WOOL))return;
            caught+=stack.getCount();
        } else if(sampling.equals("fishing")){
            if(!pickup && !stack.is(ItemTags.FISHES))return;
            if(!pickup)w.credit(stack.getCount(),"fish");
        } else if(!sampling.equals("farm"))return;
        if(pickup){
            if(pickups.size()>=384)pickups.remove(pickups.keySet().iterator().next());
            pickups.put(item.getUUID(),new Drop(j,stack.getCount()));
        }
    }

    public static String board(EntityMaid m){
        var g=current(m);
        return g!=null&&g.w.active()?g.w.order().result():"";
    }

    public static void fire(Entity agent,boolean before){
        var w=MaidWork.currentServer();
        if(w==null||w.maid()==null||agent.level()!=w.maid().level())return;
        var g=w.goods;MaidJob j=g.sprays.get(agent.getUUID());
        if(j==null)return;
        if(before){
            g.beforeFire.clear();
            g.beforeFire.addAll(agent.level().getEntitiesOfClass(LivingEntity.class,
                agent.getBoundingBox().inflate(2,1,2),x->x.isOnFire()&&(x==w.owner()||x==w.maid()
                    ||x instanceof net.minecraft.world.entity.TamableAnimal t&&t.isOwnedBy(w.owner()))));
        }else{
            g.sprays.remove(agent.getUUID());
            if(g.beforeFire.stream().anyMatch(x->!x.isOnFire()))
                w.linkedCredit(j,1,"extinguished","fire-"+agent.getUUID());
            g.beforeFire.clear();
        }
    }

    public static void hooked(EntityMaid m,boolean begin){
        var g=current(m);
        if(g!=null&&g.w.active()&&g.w.order().mode().equals("fishing"))g.sampling=begin?"fishing":"";
    }

    public static void took(EntityMaid m,ItemEntity it,int before){
        var w=MaidWork.forMaid(m);
        if(w==null)return;
        WorkGoods g=w.goods;
        Drop d=g.pickups.get(it.getUUID());
        if(d==null)return;
        int amount=Math.min(d.amount(),before-(it.isRemoved()?0:it.getItem().getCount()));
        if(amount>0){
            w.linkedCredit(d.job(),amount,"pickup",null);
            if(d.amount()==amount)g.pickups.remove(it.getUUID());
            else g.pickups.put(it.getUUID(),new Drop(d.job(),d.amount()-amount));
        }
    }

    static boolean canStaySeated(EntityMaid m, MaidJob next){
        if (!(m.getVehicle() instanceof com.github.tartaricacid.touhoulittlemaid.entity.item.EntitySit sit)) return false;
        var block = m.level().getBlockState(sit.getAssociatedBlockPos()).getBlock();
        return switch(next.result()) {
            case "gomoku" -> block instanceof com.github.tartaricacid.touhoulittlemaid.block.BlockGomoku;
            case "chess" -> block instanceof com.github.tartaricacid.touhoulittlemaid.block.BlockWChess;
            case "xiangqi" -> block instanceof com.github.tartaricacid.touhoulittlemaid.block.BlockCChess;
            default -> true;
        };
    }

    /** These two boards count player turns. The side to move at checkmate has lost. */
    private boolean chess(int turns,boolean playerTurn,boolean mate,boolean draw){
        if(seated && turns<moves){
            if(!decided){w.suspendTarget("board_reset");return false;}
            decided=false;
        }
        if(mate){
            if(!seated || turns==0){w.suspendTarget("board_reset");return false;}
            if(!decided)w.credit(1,playerTurn?"board_maid":"board_player");
            decided=true;
        }else if(draw){
            w.suspendTarget("draw");return false;
        }else w.phase(turns==0?"seated":"playing");
        moves=turns;
        return true;
    }

    private void boardTick(EntityMaid m,MaidJob j){
        boolean bedtime=m.isSleeping()||m.getScheduleDetail()==net.minecraft.world.entity.schedule.Activity.REST;
        if(!(m.getVehicle() instanceof com.github.tartaricacid.touhoulittlemaid.entity.item.EntitySit sit)){
            if(seated)w.suspendTarget(bedtime?"board_sleep":"board_left");
            return;
        }
        var pos=sit.getAssociatedBlockPos();
        if(seated&&!pos.equals(boardPos)){w.suspendTarget("board_left");return;}
        var tile=m.level().getBlockEntity(pos);
        if(!(tile instanceof com.github.tartaricacid.touhoulittlemaid.api.block.IBoardGameEntityBlock board)
                ||!sit.getUUID().equals(board.getSitId())){
            if(seated)w.suspendTarget("board_left");
            return;
        }
        if(j.result().equals("seat")){
            boardPos=pos.immutable();seated=true;
            if(bedtime)w.suspendTarget("board_sleep");
            else w.phase("seated");
            return;
        }
        if(tile instanceof com.github.tartaricacid.touhoulittlemaid.tileentity.TileEntityGomoku game){
            gomoku=true;
            // The player must place the first stone. Only the board itself identifies a won game.
            int count=game.getChessCounter();
            String status=game.getStatue().name();
            if(seated && count<moves){
                if(!decided){w.suspendTarget("board_reset");return;}
                // The board was cleared after a win in a multi-game request.
                decided=false;
            }
            if(status.equals("WIN")){
                if(seated && !decided && count>moves && count>=9){
                    decided=true;
                    moves=count;
                    w.credit(1,game.getLatestChessPoint().type==1?"gomoku_player":"gomoku_maid");
                }else if(!decided)w.suspendTarget("board_reset");
                return;
            }
            if(status.equals("DRAW")){w.suspendTarget("draw");return;}
            moves=count;
            w.phase(count==0?"seated":"playing");
        }else if(tile instanceof com.github.tartaricacid.touhoulittlemaid.tileentity.TileEntityCChess game){
            if(!chess(game.getChessCounter(),game.isPlayerTurn(),game.isCheckmate(),
                    game.isMoveNumberLimit()||game.isRepeat()))return;
        }else if(tile instanceof com.github.tartaricacid.touhoulittlemaid.tileentity.TileEntityWChess game){
            if(!chess(game.getChessCounter(),game.isPlayerTurn(),game.isCheckmate(),
                    game.isMoveNumberLimit()||game.isRepeat()))return;
        }
        boardPos=pos.immutable();seated=true;
        if(bedtime)w.suspendTarget("board_sleep");
    }

    void tick(){
        if(reservedHoney>0 && w.maid().tickCount%20==0 && MaidField.count(w.maid(),Items.HONEY_BOTTLE)==0)reservedHoney=0;
        if(!w.active())return;
        var m=w.maid();var j=w.order();
        if(j.mode().equals("board_games"))boardTick(m,j);
        if(j.mode().equals("fishing")&&m.fishing!=null)w.phase("fishing");
    }
}
