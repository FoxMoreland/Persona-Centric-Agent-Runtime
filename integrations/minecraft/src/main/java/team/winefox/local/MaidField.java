package team.winefox.local;

import com.github.tartaricacid.touhoulittlemaid.api.task.IAttackTask;
import com.github.tartaricacid.touhoulittlemaid.api.task.IMaidTask;
import com.github.tartaricacid.touhoulittlemaid.compat.slashblade.SlashBladeCompat;
import com.github.tartaricacid.touhoulittlemaid.entity.passive.EntityMaid;
import com.github.tartaricacid.touhoulittlemaid.entity.task.TaskManager;
import com.github.tartaricacid.touhoulittlemaid.util.TaskEquipUtil;
import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.world.InteractionHand;
import net.minecraft.world.entity.LivingEntity;
import net.minecraft.world.entity.player.Player;
import net.minecraft.world.item.*;
import net.minecraft.world.phys.Vec3;
import net.neoforged.neoforge.common.ItemAbilities;

import java.util.Comparator;
import java.util.Objects;
import java.util.function.Predicate;

/** Items are borrowed from live slots. Switching hands never reconstructs a saved stack. */
final class MaidField {
    private MaidField(){}
    static boolean usesYsm(EntityMaid maid){
        return net.neoforged.fml.ModList.get().isLoaded("yes_steve_model")
            && maid.isYsmModel() && !maid.getYsmModelId().isBlank();
    }
    static String mode(EntityMaid maid){return maid.getTask().getUid().getPath();}
    static IMaidTask find(String name){
        if(!MaidJob.MODES.contains(name))return null;
        return TaskManager.findTask(ResourceLocation.fromNamespaceAndPath("touhou_little_maid",name)).orElse(null);
    }
    static String item(ItemStack s){return BuiltInRegistries.ITEM.getKey(s.getItem()).toString();}
    static String type(LivingEntity e){return BuiltInRegistries.ENTITY_TYPE.getKey(e.getType()).toString();}
    static String token(LivingEntity e){
        return "t"+Long.toUnsignedString(e.getUUID().getLeastSignificantBits()^e.getUUID().getMostSignificantBits(),36);
    }
    static String tag(ItemStack s){
        return "i"+Integer.toUnsignedString(Objects.hash(WorkEquipment.itemId(s),s.getHoverName().getString(),s.getItem().getClass().getName()),36);
    }
    static boolean gun(EntityMaid m, ItemStack stack){
        var t=find("gun_attack");
        return t instanceof IAttackTask gun && gun.isWeapon(m,stack);
    }
    static String category(EntityMaid m,ItemStack s){
        if(s.isEmpty())return "";
        if(SlashBladeCompat.isSlashBladeItem(s))return "blade";
        if(s.getItem() instanceof SwordItem)return "sword";
        if(s.getItem() instanceof AxeItem)return "axe";
        if(s.getItem() instanceof BowItem)return "bow";
        if(s.getItem() instanceof CrossbowItem)return "crossbow";
        if(s.getItem() instanceof TridentItem)return "trident";
        if(find("danmaku_attack") instanceof IAttackTask t && t.isWeapon(m,s))return "gohei";
        if(s.canPerformAction(ItemAbilities.FISHING_ROD_CAST))return "rod";
        if(s.canPerformAction(ItemAbilities.SHEARS_HARVEST))return "shears";
        if(gun(m,s))return "gun";
        if(s.is(Items.BREAD))return "bread";
        return "";
    }
    static boolean specified(EntityMaid m,ItemStack s,MaidJob job){
        String ask=job.gear();
        if(s.isEmpty())return false;
        if(ask.equals("auto")||ask.equals("rare"))return true;
        if(ask.equals("specific"))return false;
        if(ask.equals("blade"))return SlashBladeCompat.isSlashBladeItem(s);
        return tag(s).equals(ask)||category(m,s).equals(ask)||item(s).equals("minecraft:"+ask);
    }
    static int count(EntityMaid m,Predicate<ItemStack> match){
        var slots=m.getAvailableInv(false);int amount=0;
        for(int i=0;i<slots.getSlots();i++){
            var s=slots.getStackInSlot(i);
            if(!s.isEmpty()&&match.test(s))amount+=s.getCount();
        }
        return amount;
    }
    static int count(EntityMaid m,Item item){return count(m,s->s.is(item));}
    static boolean equip(EntityMaid m,Predicate<ItemStack> match){
        if(match.test(m.getMainHandItem()))return true;
        if(!m.getOffhandItem().isEmpty() && match.test(m.getOffhandItem())){
            var old=m.getMainHandItem();m.setItemInHand(InteractionHand.MAIN_HAND,m.getOffhandItem());
            m.setItemInHand(InteractionHand.OFF_HAND,old);return true;
        }
        return TaskEquipUtil.tryEquipFromBackpack(m,s->!s.isEmpty()&&match.test(s));
    }

    private static void describe(JsonArray out, EntityMaid m,ItemStack s,int slot){
        if(s.isEmpty() || out.size()>=48)return;
        JsonObject j=new JsonObject();
        String kind=category(m,s);
        j.addProperty("key",tag(s));j.addProperty("name",s.getHoverName().getString());
        j.addProperty("count",s.getCount());j.addProperty("type",item(s));j.addProperty("slot",slot);
        if(!kind.isEmpty())j.addProperty("kind",kind);
        WorkEquipment.describe(j,m,s,kind);
        if(s.isDamageableItem()){
            j.addProperty("left",s.getMaxDamage()-s.getDamageValue());j.addProperty("total",s.getMaxDamage());
        }
        out.add(j);
    }

    private static JsonArray nearbyStations(EntityMaid maid, ServerPlayer owner){
        // Inspect only loaded, nearby workshop blocks. Names suffice for conversation.
        var names=new java.util.LinkedHashSet<String>();
        var center=maid.blockPosition();
        var chunks=owner.serverLevel().getChunkSource();
        for(int x=(center.getX()-8)>>4; x<=((center.getX()+8)>>4); x++){
            for(int z=(center.getZ()-8)>>4; z<=((center.getZ()+8)>>4); z++){
                var chunk=chunks.getChunkNow(x,z);
                if(chunk==null)continue;
                for(var tile:chunk.getBlockEntities().values()){
                    if(tile.isRemoved() || !center.closerThan(tile.getBlockPos(),8))continue;
                    if(tile instanceof com.github.tartaricacid.touhoulittlemaid.api.block.IBoardGameEntityBlock
                            || tile instanceof net.minecraft.world.level.block.entity.BeehiveBlockEntity){
                        names.add(tile.getBlockState().getBlock().getName().getString());
                    }
                }
            }
        }
        JsonArray out=new JsonArray();names.forEach(out::add);
        return out;
    }

    static JsonObject inspect(EntityMaid m,ServerPlayer owner){
        JsonObject data=new JsonObject();data.addProperty("version",1);
        JsonArray modes=new JsonArray(),items=new JsonArray(),targets=new JsonArray();
        for(IMaidTask t:TaskManager.getTaskIndex()){
            String path=t.getUid().getPath();
            if(MaidJob.MODES.contains(path)&&t.getUid().getNamespace().equals("touhou_little_maid")
                    && !t.isHidden(m)&&t.isEnable(m))modes.add(path);
        }
        data.add("modes",modes);
        var bag=m.getAvailableBackpackInv();
        describe(items,m,m.getMainHandItem(),-1);
        describe(items,m,m.getOffhandItem(),-2);
        for(int i=0;i<bag.getSlots();i++)describe(items,m,bag.getStackInSlot(i),i);
        data.add("items",items);
        data.add("stations",nearbyStations(m,owner));
        var nearby=m.level().getEntitiesOfClass(LivingEntity.class,owner.getBoundingBox().inflate(25),
            e->e!=m&&!(e instanceof Player)&&e.isAlive()&&owner.hasLineOfSight(e));
        nearby.sort(Comparator.comparingDouble(owner::distanceToSqr));
        Vec3 eye=owner.getEyePosition(),end=eye.add(owner.getLookAngle().scale(25));
        boolean looking=false;
        for(LivingEntity e:nearby){
            boolean aim=!looking&&e.getBoundingBox().inflate(.15).clip(eye,end).isPresent();
            if(!aim&&targets.size()>=15)continue;
            JsonObject j=new JsonObject();j.addProperty("name",e.getType().getDescription().getString());
            j.addProperty("type",type(e));j.addProperty("key",token(e));
            j.addProperty("distance",Math.round(owner.distanceTo(e)));
            if(aim){looking=true;j.addProperty("aim",true);}
            targets.add(j);
        }
        data.add("targets",targets);
        return data;
    }
}
